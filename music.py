"""Music search, playlists and voice controls for Liebe.

Audio is streamed through FFmpeg. Search/playlist metadata is obtained with
yt-dlp; tracks are resolved only when they are about to play so signed stream
URLs are refreshed instead of being stored in the queue for long periods.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import discord
import yt_dlp
from discord import app_commands
from discord.ext import commands

log = logging.getLogger("liebe.music")

YDL_OPTIONS = {
    "format": "bestaudio/best",
    "noplaylist": True,
    "quiet": True,
    "no_warnings": True,
    "ignoreerrors": True,
    "extract_flat": False,
    "socket_timeout": 15,
}
PLAYLIST_OPTIONS = {
    "quiet": True,
    "no_warnings": True,
    "ignoreerrors": True,
    "extract_flat": "in_playlist",
    "noplaylist": False,
    "playlistend": 50,
    "socket_timeout": 18,
}
FFMPEG_RECONNECT = "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
MAX_QUEUE = 100
MAX_SEARCH_RESULTS = 10
MAX_PLAYLIST_TRACKS = 50
VOLUME_MAX = 1.0


def _duration(value: Any) -> str:
    if value is None:
        return "Live / unknown"
    seconds = max(0, int(value))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _webpage_url(info: dict[str, Any]) -> str:
    url = info.get("webpage_url") or info.get("original_url")
    if url:
        return str(url)
    raw = info.get("url")
    if raw and str(raw).startswith(("http://", "https://")):
        return str(raw)
    video_id = info.get("id")
    extractor = str(info.get("extractor_key") or info.get("ie_key") or "").lower()
    if video_id and extractor.startswith("youtube"):
        return f"https://www.youtube.com/watch?v={video_id}"
    return ""


def _metadata_track(info: dict[str, Any]) -> dict[str, Any] | None:
    page_url = _webpage_url(info)
    if not page_url:
        return None
    return {
        "title": str(info.get("title") or "Unknown track")[:250],
        "stream_url": None,
        "webpage_url": page_url,
        "thumbnail": info.get("thumbnail"),
        "duration_str": _duration(info.get("duration")),
        "duration": info.get("duration"),
        "requester": None,
    }


def _is_playlist_url(query: str) -> bool:
    parsed = urlparse(query.strip())
    host = (parsed.hostname or "").lower()
    is_youtube = host == "youtu.be" or host.endswith("youtube.com") or host.endswith("youtube-nocookie.com")
    return parsed.scheme in {"http", "https"} and is_youtube and bool(parse_qs(parsed.query).get("list"))


class MusicSearchView(discord.ui.View):
    def __init__(self, cog: "MusicCog", requester_id: int, guild_id: int, tracks: list[dict[str, Any]]):
        super().__init__(timeout=90)
        self.cog = cog
        self.requester_id = requester_id
        self.guild_id = guild_id
        self.tracks = tracks
        self.processing = False
        options = [
            discord.SelectOption(
                label=track["title"][:95],
                description=track["duration_str"][:95],
                value=str(index),
            )
            for index, track in enumerate(tracks[:MAX_SEARCH_RESULTS])
        ]
        select = discord.ui.Select(placeholder="Choose the song to play", min_values=1, max_values=1, options=options)
        select.callback = self.choose_track
        self.add_item(select)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.requester_id:
            await interaction.response.send_message("Only the person who searched can choose a result.", ephemeral=True)
            return False
        if interaction.guild_id != self.guild_id:
            await interaction.response.send_message("This search belongs to a different server.", ephemeral=True)
            return False
        return True

    async def choose_track(self, interaction: discord.Interaction):
        if self.processing:
            return await interaction.response.send_message("Your song selection is already being processed.", ephemeral=True)
        self.processing = True
        for child in self.children:
            child.disabled = True
        index = int(self.children[0].values[0])
        if index >= len(self.tracks):
            return await interaction.response.send_message("That search result has expired. Search again.", ephemeral=True)
        await self.cog.enqueue_tracks(interaction, [self.tracks[index]])
        try:
            await interaction.message.edit(view=self)
        except discord.HTTPException:
            pass

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True


class MusicPanelView(discord.ui.View):
    def __init__(self, cog: "MusicCog", guild_id: int):
        super().__init__(timeout=1800)
        self.cog = cog
        self.guild_id = guild_id

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or interaction.guild.id != self.guild_id:
            await interaction.response.send_message("This panel belongs to another server.", ephemeral=True)
            return False
        if not self.cog.user_can_control(interaction):
            await interaction.response.send_message("Join the same voice channel as Liebe to use these controls.", ephemeral=True)
            return False
        return True

    async def refresh(self, interaction: discord.Interaction):
        await interaction.response.edit_message(embed=self.cog.build_panel_embed(interaction.guild), view=self)

    @discord.ui.button(emoji="⏯️", label="Pause / Resume", style=discord.ButtonStyle.primary, row=0)
    async def play_pause(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        if not vc:
            return await interaction.response.send_message("Liebe is not in a voice channel.", ephemeral=True)
        state = self.cog.get_guild_state(self.guild_id)
        if vc.is_playing():
            state["paused_at"] = time.monotonic()
            vc.pause()
        elif vc.is_paused():
            paused_at = state.get("paused_at")
            if paused_at is not None and state.get("started_at") is not None:
                state["started_at"] += time.monotonic() - paused_at
            state["paused_at"] = None
            vc.resume()
        else:
            return await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)
        await self.refresh(interaction)

    @discord.ui.button(emoji="⏪", label="Rewind 10s", style=discord.ButtonStyle.secondary, row=0)
    async def rewind(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        if not state.get("current"):
            return await interaction.response.send_message("Nothing is playing.", ephemeral=True)
        if not state["current"].get("duration"):
            return await interaction.response.send_message("This live or unknown-length stream cannot be rewound reliably.", ephemeral=True)
        elapsed = self.cog.elapsed_seconds(state)
        target = max(0.0, elapsed - 10.0)
        vc = interaction.guild.voice_client
        if not vc or not (vc.is_playing() or vc.is_paused()):
            return await interaction.response.send_message("Nothing is playing.", ephemeral=True)
        state["restart_seek"] = target
        state["manual_restart"] = True
        vc.stop()
        await self.refresh(interaction)

    @discord.ui.button(emoji="⏭️", label="Skip", style=discord.ButtonStyle.secondary, row=0)
    async def skip_song(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        if not vc or not (vc.is_playing() or vc.is_paused()):
            return await interaction.response.send_message("Nothing is playing.", ephemeral=True)
        state = self.cog.get_guild_state(self.guild_id)
        state["current"] = None
        state["started_at"] = None
        state["paused_at"] = None
        vc.stop()
        await self.refresh(interaction)

    @discord.ui.button(emoji="⏹️", label="Stop", style=discord.ButtonStyle.danger, row=0)
    async def stop_music(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        state["queue"].clear()
        state["current"] = None
        state["loop"] = False
        state["started_at"] = None
        state["paused_at"] = None
        vc = interaction.guild.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
        await self.refresh(interaction)

    @discord.ui.button(emoji="🔁", label="Loop", style=discord.ButtonStyle.secondary, row=1)
    async def toggle_loop(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        state["loop"] = not state["loop"]
        await self.refresh(interaction)

    @discord.ui.button(emoji="🔉", label="-10%", style=discord.ButtonStyle.secondary, row=1)
    async def vol_down(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        state["volume"] = max(0.0, round(state["volume"] - 0.1, 1))
        vc = interaction.guild.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = state["volume"]
        await self.refresh(interaction)

    @discord.ui.button(emoji="🔊", label="+10%", style=discord.ButtonStyle.secondary, row=1)
    async def vol_up(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        state["volume"] = min(VOLUME_MAX, round(state["volume"] + 0.1, 1))
        vc = interaction.guild.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = state["volume"]
        await self.refresh(interaction)

    @discord.ui.button(emoji="💯", label="Max Volume", style=discord.ButtonStyle.success, row=1)
    async def max_volume(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        state["volume"] = VOLUME_MAX
        vc = interaction.guild.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = VOLUME_MAX
        await self.refresh(interaction)

    @discord.ui.button(emoji="📜", label="Queue", style=discord.ButtonStyle.success, row=2)
    async def show_queue(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        if not state["queue"]:
            return await interaction.response.send_message("The queue is empty.", ephemeral=True)
        lines = [f"**{i}.** {track['title']} · `{track['duration_str']}`" for i, track in enumerate(state["queue"][:15], 1)]
        if len(state["queue"]) > 15:
            lines.append(f"…and {len(state['queue']) - 15} more")
        await interaction.response.send_message(embed=discord.Embed(title="🎶 Up Next", description="\n".join(lines), color=discord.Color.blurple()), ephemeral=True)

    @discord.ui.button(emoji="🧹", label="Clear Queue", style=discord.ButtonStyle.danger, row=2)
    async def clear_queue(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        count = len(state["queue"])
        state["queue"].clear()
        await interaction.response.send_message(f"Cleared **{count}** queued track(s). The current song will keep playing.", ephemeral=True)


class MusicCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.guild_states: dict[int, dict[str, Any]] = {}
        self.guild_locks: dict[int, asyncio.Lock] = {}

    @staticmethod
    def voice_stack_error() -> str | None:
        if not shutil.which("ffmpeg"):
            return "FFmpeg is missing from the host."
        try:
            if not discord.opus.is_loaded():
                discord.opus.load_opus("libopus.so.0")
        except (OSError, AttributeError):
            return "The Opus audio library could not be loaded."
        return None

    def get_guild_state(self, guild_id: int) -> dict[str, Any]:
        return self.guild_states.setdefault(guild_id, {
            "queue": [], "current": None, "volume": 0.5, "loop": False,
            "started_at": None, "paused_at": None, "manual_restart": False,
            "restart_seek": 0.0, "starting": False,
        })

    @staticmethod
    def get_user_voice_channel(interaction: discord.Interaction):
        voice = getattr(interaction.user, "voice", None)
        return getattr(voice, "channel", None)

    def user_can_control(self, interaction: discord.Interaction) -> bool:
        vc = interaction.guild.voice_client if interaction.guild else None
        user_channel = self.get_user_voice_channel(interaction)
        return bool(vc and user_channel and vc.channel and vc.channel.id == user_channel.id)

    @staticmethod
    def elapsed_seconds(state: dict[str, Any]) -> float:
        started = state.get("started_at")
        if started is None:
            return 0.0
        now = state.get("paused_at") or time.monotonic()
        return max(0.0, now - started)

    def build_panel_embed(self, guild: discord.Guild) -> discord.Embed:
        state = self.get_guild_state(guild.id)
        vc = guild.voice_client
        current = state["current"]
        if current and vc and (vc.is_playing() or vc.is_paused()):
            status = "⏸️ Paused" if vc.is_paused() else "▶️ Playing"
            now_playing = f"**[{current['title']}]({current['webpage_url']})**" if current.get("webpage_url") else f"**{current['title']}**"
            duration = current["duration_str"]
            elapsed = self.elapsed_seconds(state)
            progress = f"{_duration(elapsed)} / {duration}"
        else:
            status, now_playing, duration, progress = "⏹️ Idle", "Nothing playing right now.", "—", "—"
        embed = discord.Embed(title="🎛️ Liebe Music", color=discord.Color.blurple())
        embed.add_field(name="Now Playing", value=now_playing[:1024], inline=False)
        embed.add_field(name="Status", value=status, inline=True)
        embed.add_field(name="Progress", value=progress, inline=True)
        embed.add_field(name="Volume", value=f"{int(state['volume'] * 100)}%", inline=True)
        embed.add_field(name="Loop current track", value="On" if state["loop"] else "Off", inline=True)
        embed.add_field(name="Queue", value=str(len(state["queue"])), inline=True)
        if current and current.get("thumbnail"):
            embed.set_thumbnail(url=current["thumbnail"])
        embed.set_footer(text="/playmusic searches songs or adds a YouTube playlist. Controls are for listeners in Liebe's voice channel.")
        return embed

    @staticmethod
    def _extract_single(url: str) -> dict[str, Any] | None:
        with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info:
            return None
        if info.get("entries") is not None:
            info = next((entry for entry in info["entries"] if entry), None)
        if not info:
            return None
        track = _metadata_track(info)
        if not track:
            return None
        track["stream_url"] = info.get("url")
        return track if track["stream_url"] else None

    async def search_tracks(self, query: str) -> list[dict[str, Any]]:
        search = query.strip()
        if not search:
            return []
        target = search if search.startswith(("https://", "http://")) else f"ytsearch{MAX_SEARCH_RESULTS}:{search}"
        def extract():
            with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
                return ydl.extract_info(target, download=False)
        info = await asyncio.to_thread(extract)
        if not info:
            return []
        entries = info.get("entries") if isinstance(info, dict) else None
        if entries is None:
            entries = [info]
        tracks = []
        for entry in entries:
            if not entry:
                continue
            track = _metadata_track(entry)
            if track:
                tracks.append(track)
            if len(tracks) >= MAX_SEARCH_RESULTS:
                break
        return tracks

    async def extract_playlist(self, url: str) -> tuple[str, list[dict[str, Any]]]:
        def extract():
            with yt_dlp.YoutubeDL(PLAYLIST_OPTIONS) as ydl:
                return ydl.extract_info(url, download=False)
        info = await asyncio.to_thread(extract)
        if not info:
            return "Playlist", []
        title = str(info.get("title") or "YouTube playlist")[:200]
        tracks = []
        for entry in (info.get("entries") or [])[:MAX_PLAYLIST_TRACKS]:
            if not entry:
                continue
            track = _metadata_track(entry)
            if track:
                tracks.append(track)
        return title, tracks

    async def _ensure_voice(self, interaction: discord.Interaction) -> discord.VoiceClient | None:
        guild = interaction.guild
        channel = self.get_user_voice_channel(interaction)
        if not guild or not channel:
            await interaction.followup.send("Join a voice channel first.", ephemeral=True)
            return None
        vc = guild.voice_client
        if vc and not vc.is_connected():
            vc = None
        if vc and vc.channel and vc.channel.id != channel.id:
            await interaction.followup.send("Liebe is already active in another voice channel. I won't move it away from those listeners.", ephemeral=True)
            return None
        if not vc:
            permissions = channel.permissions_for(guild.me)
            if not permissions.connect or not permissions.speak:
                await interaction.followup.send("I need **Connect** and **Speak** permissions in that voice channel.", ephemeral=True)
                return None
            try:
                vc = await channel.connect()
            except (discord.Forbidden, discord.HTTPException) as error:
                log.warning("Voice connect failed in guild %s: %s", guild.id, error)
                await interaction.followup.send("I couldn't join that voice channel. Check my Connect/Speak permissions and try again.", ephemeral=True)
                return None
        return vc

    async def enqueue_tracks(self, interaction: discord.Interaction, tracks: list[dict[str, Any]], already_deferred: bool = False, source_label: str | None = None):
        guild = interaction.guild
        if not guild:
            message = "Use this command in a server."
            if already_deferred:
                return await interaction.followup.send(message, ephemeral=True)
            return await interaction.response.send_message(message, ephemeral=True)
        voice_error = self.voice_stack_error()
        if voice_error:
            message = f"Music playback is not ready: {voice_error}"
            if already_deferred:
                return await interaction.followup.send(message, ephemeral=True)
            return await interaction.response.send_message(message, ephemeral=True)
        if not already_deferred:
            await interaction.response.defer(ephemeral=True, thinking=True)
        lock = self.guild_locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            state = self.get_guild_state(guild.id)
            if len(state["queue"]) + len(tracks) > MAX_QUEUE:
                return await interaction.followup.send(f"The queue can hold up to {MAX_QUEUE} upcoming tracks. Remove some tracks first.", ephemeral=True)
            vc = await self._ensure_voice(interaction)
            if not vc:
                return
            # A manual disconnect or lost voice session can leave stale
            # current-track state behind. Clear it before accepting new work.
            if not state["starting"] and not vc.is_playing() and not vc.is_paused() and state["current"] is not None:
                state["current"] = None
                state["started_at"] = None
                state["paused_at"] = None
                state["loop"] = False
            for track in tracks:
                item = dict(track)
                item["requester"] = interaction.user.id
                state["queue"].append(item)
            position = len(state["queue"])
            if not vc.is_playing() and not vc.is_paused() and state["current"] is None and not state["starting"]:
                await self._start_next(guild)
                label = f" from **{discord.utils.escape_markdown(source_label[:80])}**" if source_label else ""
                await interaction.followup.send(f"▶️ Added **{len(tracks)}** track(s){label}. Playback is starting.", ephemeral=True)
            else:
                label = f" from **{discord.utils.escape_markdown(source_label[:80])}**" if source_label else ""
                await interaction.followup.send(f"➕ Added **{len(tracks)}** track(s){label} to the queue. Last new position: **{position}**.", ephemeral=True)

    async def _resolve_and_play(self, guild: discord.Guild, track: dict[str, Any], seek_seconds: float = 0.0):
        state = self.get_guild_state(guild.id)
        url = track.get("webpage_url")
        if not url:
            raise ValueError("Track has no source URL")
        refreshed = await asyncio.wait_for(asyncio.to_thread(self._extract_single, url), timeout=25)
        if not refreshed:
            raise ValueError("Source did not return a playable audio stream")
        track.update(refreshed)
        if not shutil.which("ffmpeg"):
            raise RuntimeError("FFmpeg executable is missing")
        before = FFMPEG_RECONNECT
        if seek_seconds > 0:
            before = f"-ss {seek_seconds:.2f} {before}"
        source = discord.PCMVolumeTransformer(
            discord.FFmpegPCMAudio(track["stream_url"], before_options=before, options="-vn"),
            volume=state["volume"],
        )
        vc = guild.voice_client
        if not vc or not vc.is_connected():
            raise RuntimeError("Voice connection was lost")
        state["started_at"] = time.monotonic() - seek_seconds
        state["paused_at"] = None

        def after_playing(error: Exception | None):
            if error:
                log.warning("Playback ended with an audio error in guild %s: %s", guild.id, error)
            def schedule_next():
                if state.get("manual_restart"):
                    target = float(state.get("restart_seek", 0.0))
                    state["manual_restart"] = False
                    asyncio.create_task(self._restart_current(guild, target))
                    return
                if error:
                    state["loop"] = False
                    state["current"] = None
                state["started_at"] = None
                state["paused_at"] = None
                asyncio.create_task(self._start_next(guild))
            try:
                self.bot.loop.call_soon_threadsafe(schedule_next)
            except RuntimeError:
                log.debug("Event loop closed while advancing music in guild %s", guild.id)

        vc.play(source, after=after_playing)

    async def _start_next(self, guild: discord.Guild):
        state = self.get_guild_state(guild.id)
        if state["starting"]:
            return
        state["starting"] = True
        try:
            vc = guild.voice_client
            if not vc or not vc.is_connected():
                state["current"] = None
                return
            if state["loop"] and state["current"]:
                track = state["current"]
            elif state["queue"]:
                track = state["queue"].pop(0)
                state["current"] = track
            else:
                state["current"] = None
                state["started_at"] = None
                state["paused_at"] = None
                return
            try:
                await self._resolve_and_play(guild, track, 0.0)
            except Exception:
                log.exception("Could not resolve/start track %s in guild %s", track.get("title"), guild.id)
                state["current"] = None
                state["loop"] = False
                state["started_at"] = None
                state["paused_at"] = None
                if state["queue"]:
                    asyncio.create_task(self._start_next(guild))
        finally:
            state["starting"] = False

    async def _restart_current(self, guild: discord.Guild, seek_seconds: float):
        await asyncio.sleep(0.2)
        state = self.get_guild_state(guild.id)
        track = state.get("current")
        if not track:
            return
        try:
            await self._resolve_and_play(guild, track, seek_seconds)
        except Exception:
            log.exception("Could not seek current track in guild %s; retrying from the beginning", guild.id)
            try:
                await self._resolve_and_play(guild, track, 0.0)
            except Exception:
                log.exception("Could not restart current track in guild %s", guild.id)
                state["current"] = None
                state["loop"] = False
                await self._start_next(guild)

    @app_commands.guild_only()
    @app_commands.command(name="playmusic", description="Search songs with live suggestions or add a YouTube playlist.")
    @app_commands.describe(song="Song name, supported video URL, or YouTube playlist URL")
    async def play_music(self, interaction: discord.Interaction, song: str):
        if not self.get_user_voice_channel(interaction):
            return await interaction.response.send_message("Join a voice channel first, then search for music.", ephemeral=True)
        voice_error = self.voice_stack_error()
        if voice_error:
            return await interaction.response.send_message(f"Music playback is not ready: {voice_error} Deploy the included Docker setup and check the host logs.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if _is_playlist_url(song):
                title, tracks = await asyncio.wait_for(self.extract_playlist(song), timeout=45)
                if not tracks:
                    return await interaction.followup.send("I couldn't read any playable tracks from that playlist. Check that it is public or unlisted and try again.", ephemeral=True)
                await self.enqueue_tracks(interaction, tracks, already_deferred=True, source_label=title)
                return
            # A URL selected from Discord autocomplete is already the exact
            # requested result. Resolve it directly instead of showing a
            # second, redundant result picker.
            if song.strip().startswith(("https://", "http://")):
                selected = await asyncio.wait_for(self.search_tracks(song.strip()), timeout=30)
                if not selected:
                    return await interaction.followup.send("That selected track is no longer available. Search again for another result.", ephemeral=True)
                await self.enqueue_tracks(interaction, selected[:1], already_deferred=True)
                return
            tracks = await asyncio.wait_for(self.search_tracks(song), timeout=30)
        except asyncio.TimeoutError:
            return await interaction.followup.send("That search took too long. Try again with a shorter query.", ephemeral=True)
        except Exception:
            log.exception("Music search failed")
            return await interaction.followup.send("I couldn't search that track. The source may be unavailable; try another search or URL.", ephemeral=True)
        if not tracks:
            return await interaction.followup.send("No playable results found for that search.", ephemeral=True)
        lines = [f"**{i}.** {track['title']} · `{track['duration_str']}`" for i, track in enumerate(tracks, 1)]
        view = MusicSearchView(self, interaction.user.id, interaction.guild_id, tracks)
        await interaction.followup.send(embed=discord.Embed(title="🔎 Choose a song", description="\n".join(lines), color=discord.Color.blurple()), view=view, ephemeral=True)

    @play_music.autocomplete("song")
    async def play_music_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Show live YouTube matches in Discord's native slash autocomplete."""
        query = (current or "").strip()
        if len(query) < 2 or _is_playlist_url(query):
            return []
        try:
            # Discord autocomplete has a short response deadline. Keep this
            # bounded and fail closed to an empty suggestion list.
            tracks = await asyncio.wait_for(self.search_tracks(query), timeout=2.1)
        except Exception:
            log.debug("Music autocomplete search failed or timed out", exc_info=True)
            return []
        choices: list[app_commands.Choice[str]] = []
        seen: set[str] = set()
        for track in tracks[:MAX_SEARCH_RESULTS]:
            url = str(track.get("webpage_url") or "")
            if not url or url in seen:
                continue
            seen.add(url)
            title = str(track.get("title") or "Unknown track")
            duration = str(track.get("duration_str") or "")
            label = f"{title} · {duration}" if duration else title
            choices.append(app_commands.Choice(name=label[:100], value=url[:100]))
        return choices

    @app_commands.guild_only()
    @app_commands.command(name="joinmusic", description="Join your current voice channel if it is not already busy elsewhere.")
    async def join_music(self, interaction: discord.Interaction):
        channel = self.get_user_voice_channel(interaction)
        if not channel:
            return await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
        vc = interaction.guild.voice_client
        if vc and vc.channel and vc.channel.id != channel.id:
            return await interaction.response.send_message("Liebe is already in another voice channel. I won't move it away from those listeners.", ephemeral=True)
        if vc:
            return await interaction.response.send_message("I'm already in your voice channel.", ephemeral=True)
        permissions = channel.permissions_for(interaction.guild.me)
        if not permissions.connect or not permissions.speak:
            return await interaction.response.send_message("I need Connect and Speak permissions in that voice channel.", ephemeral=True)
        try:
            await channel.connect()
            await interaction.response.send_message(f"🔊 Joined **{channel.name}**.")
        except (discord.Forbidden, discord.HTTPException):
            await interaction.response.send_message("I couldn't join that channel. Check my permissions and try again.", ephemeral=True)

    @app_commands.guild_only()
    @app_commands.command(name="musicpanel", description="Open Liebe's interactive music controls.")
    async def music_panel(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("Use this command in a server.", ephemeral=True)
        await interaction.response.send_message(embed=self.build_panel_embed(interaction.guild), view=MusicPanelView(self, interaction.guild.id), ephemeral=False)


async def setup(bot: commands.Bot):
    await bot.add_cog(MusicCog(bot))
