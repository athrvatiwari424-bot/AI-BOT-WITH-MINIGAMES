"""Music search, playlists and voice controls for Liebe.

Audio is streamed through FFmpeg. Search/playlist metadata is obtained with
yt-dlp; tracks are resolved only when they are about to play so signed stream
URLs are refreshed instead of being stored in the queue for long periods.
"""
from __future__ import annotations

import asyncio
import logging
import shlex
import shutil
import time
import uuid
from typing import Any
from urllib.parse import parse_qs, quote_plus, urlparse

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
AUTOCOMPLETE_TIMEOUT = 2.65
AUTOCOMPLETE_CACHE_SECONDS = 600
MAX_PLAYLIST_TRACKS = 50
MAX_TRACK_DURATION_SECONDS = 15 * 60  # Reject long-form videos/movies from song search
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
        # Some extractors require the same HTTP headers used during extraction
        # when FFmpeg opens the signed media URL (notably User-Agent/Referer).
        "http_headers": dict(info.get("http_headers") or {}),
        "source": str(info.get("extractor_key") or info.get("ie_key") or urlparse(page_url).hostname or "music"),
    }


def _is_playlist_url(query: str) -> bool:
    parsed = urlparse(query.strip())
    host = (parsed.hostname or "").lower()
    is_youtube = host == "youtu.be" or host.endswith("youtube.com") or host.endswith("youtube-nocookie.com")
    return parsed.scheme in {"http", "https"} and is_youtube and bool(parse_qs(parsed.query).get("list"))


class AudioProbeSource(discord.AudioSource):
    """Count real PCM frames leaving FFmpeg and expose silence/failure in logs."""
    def __init__(self, source: discord.AudioSource, guild_id: int, title: str):
        self.source = source
        self.guild_id = guild_id
        self.title = title
        self.frames = 0
        self.bytes_read = 0
        self.non_silent_frames = 0

    def read(self) -> bytes:
        data = self.source.read()
        if data:
            self.frames += 1
            self.bytes_read += len(data)
            if any(data):
                self.non_silent_frames += 1
            if self.frames == 1:
                log.warning("Music: first PCM frame guild=%s bytes=%s nonzero=%s title=%r",
                            self.guild_id, len(data), bool(any(data)), self.title)
        return data

    def is_opus(self) -> bool:
        return self.source.is_opus()

    def cleanup(self) -> None:
        try:
            self.source.cleanup()
        finally:
            log.warning(
                "Music: audio source ended guild=%s title=%r frames=%s bytes=%s non_silent_frames=%s",
                self.guild_id, self.title, self.frames, self.bytes_read, self.non_silent_frames,
            )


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
        # External provider searches are intentionally not run during Discord
        # autocomplete: Discord's interaction deadline is too short for yt-dlp.
        self.autocomplete_cache: dict[str, tuple[float, dict[str, Any]]] = {}
        self.autocomplete_queries: dict[str, tuple[float, str]] = {}
        self.panel_tasks: dict[int, asyncio.Task] = {}
        self.panel_messages: dict[int, discord.Message] = {}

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
            "restart_seek": 0.0, "starting": False, "last_error": None,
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
        if current and state.get("starting"):
            status, now_playing, duration, progress = "⏳ Resolving audio", f"**{current.get('title', 'Unknown track')}**", current.get("duration_str", "—"), "Starting…"
        elif current and vc and (vc.is_playing() or vc.is_paused()):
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
        embed.add_field(name="Voice connection", value=(f"Connected: {vc.channel.mention}" if vc and vc.is_connected() and vc.channel else "Not connected"), inline=False)
        if current and current.get("thumbnail"):
            embed.set_thumbnail(url=current["thumbnail"])
        if state.get("last_error"):
            embed.add_field(name="Last playback error", value=str(state["last_error"])[:900], inline=False)
        embed.set_footer(text="/playmusic searches songs or adds a YouTube playlist. Controls are for listeners in Liebe's voice channel.")
        return embed

    @staticmethod
    def _extract_single(url: str) -> dict[str, Any] | None:
        # Resolve a fresh media URL immediately before playback. YouTube may
        # return formats[] without a top-level url, so select an audio-capable
        # HTTP format explicitly instead of treating that valid result as empty.
        options = dict(YDL_OPTIONS)
        options.update({
            "format": "bestaudio[protocol^=http]/best[protocol^=http]/bestaudio/best",
            "noplaylist": True,
            "ignoreerrors": False,
        })
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info:
            log.error("Music: yt-dlp returned empty metadata for URL %s", url)
            return None
        if info.get("entries") is not None:
            info = next((entry for entry in info["entries"] if entry), None)
        if not info:
            return None
        duration = info.get("duration")
        if duration is None or float(duration) <= 0 or float(duration) > MAX_TRACK_DURATION_SECONDS:
            raise ValueError("This result is not a song-length track (maximum 15 minutes). Search for the song version instead of a full video.")
        track = _metadata_track(info)
        if not track:
            return None

        stream_url = info.get("url")
        if not stream_url:
            candidates = list(info.get("requested_formats") or [])
            candidates += list(info.get("formats") or [])
            playable = []
            for fmt in candidates:
                media_url = fmt.get("url")
                if not media_url or not str(media_url).startswith(("http://", "https://")):
                    continue
                if fmt.get("acodec") in (None, "none"):
                    continue
                playable.append(fmt)
            if playable:
                # Prefer audio-only formats, then the highest available audio bitrate.
                playable.sort(key=lambda f: (
                    f.get("vcodec") in (None, "none"),
                    float(f.get("abr") or f.get("tbr") or 0),
                ), reverse=True)
                stream_url = playable[0].get("url")
                if playable[0].get("http_headers"):
                    track["http_headers"] = dict(playable[0]["http_headers"])
        if not stream_url:
            log.error(
                "yt-dlp returned no playable audio URL for %s (extractor=%s, formats=%s)",
                url, info.get("extractor_key"), len(info.get("formats") or []),
            )
            return None
        track["stream_url"] = stream_url
        return track

    @staticmethod
    def _extract_search_provider(target: str) -> list[dict[str, Any]]:
        # Flat extraction avoids resolving every media stream just to display
        # suggestions. The selected webpage URL is fully resolved at playback.
        options = {
            "quiet": True, "no_warnings": True, "ignoreerrors": True,
            "noplaylist": True, "extract_flat": True, "socket_timeout": 4,
            "skip_download": True,
        }
        with yt_dlp.YoutubeDL(options) as ydl:
            info = ydl.extract_info(target, download=False)
        if not info:
            return []
        entries = info.get("entries") if isinstance(info, dict) else None
        if entries is None:
            entries = [info]
        found = []
        for entry in entries:
            if not entry:
                continue
            duration = entry.get("duration")
            # Flat search entries often omit duration. Keep them in search;
            # the selected result is fully resolved and duration-checked before
            # it can enter playback. Known long-form videos are filtered here.
            if duration is not None and (float(duration) <= 0 or float(duration) > MAX_TRACK_DURATION_SECONDS):
                continue
            track = _metadata_track(entry)
            if track:
                found.append(track)
            if len(found) >= MAX_SEARCH_RESULTS:
                break
        return found

    async def search_tracks(self, query: str) -> list[dict[str, Any]]:
        search = query.strip()
        if not search:
            return []
        if search.startswith(("https://", "http://")):
            # Pass through any URL supported by yt-dlp (YouTube, SoundCloud,
            # Bandcamp and other extractors), not just YouTube links.
            def extract_url():
                with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
                    return ydl.extract_info(search, download=False)
            info = await asyncio.to_thread(extract_url)
            if not info:
                return []
            entries = info.get("entries") if isinstance(info, dict) else None
            if entries is None:
                entries = [info]
            tracks = []
            for entry in entries:
                if entry:
                    duration = entry.get("duration")
                    if duration is None or float(duration) <= 0 or float(duration) > MAX_TRACK_DURATION_SECONDS:
                        continue
                    track = _metadata_track(entry)
                    if track:
                        tracks.append(track)
                if len(tracks) >= MAX_SEARCH_RESULTS:
                    break
            return tracks

        # Search more than one catalogue. Each provider is isolated so a
        # failure or block at one source does not suppress the other source.
        # YouTube Music's Songs section avoids generic video search results
        # (films, trailers, compilations). SoundCloud is an independent fallback.
        youtube_music_url = f"https://music.youtube.com/search?q={quote_plus(search)}#songs"
        # SoundCloud first: YouTube frequently returns anti-bot challenges from
        # cloud hosts. Keep YouTube Music as a secondary catalogue, never as the
        # only source. Provider identity is displayed in the picker.
        targets = [f"scsearch{MAX_SEARCH_RESULTS}:{search}", youtube_music_url]
        results = await asyncio.gather(
            *(asyncio.to_thread(self._extract_search_provider, target) for target in targets),
            return_exceptions=True,
        )
        merged: list[dict[str, Any]] = []
        seen: set[str] = set()
        for result in results:
            if isinstance(result, Exception):
                log.debug("A music search provider failed for %r: %s", search, result)
                continue
            for track in result:
                url = track.get("webpage_url")
                if url and url not in seen:
                    seen.add(url)
                    merged.append(track)
        return merged[:MAX_SEARCH_RESULTS * 2]

    def _purge_autocomplete_cache(self) -> None:
        now = time.monotonic()
        for key, (stamp, _) in list(self.autocomplete_cache.items()):
            if now - stamp > AUTOCOMPLETE_CACHE_SECONDS:
                self.autocomplete_cache.pop(key, None)
        for key, (stamp, _) in list(self.autocomplete_queries.items()):
            if now - stamp > AUTOCOMPLETE_CACHE_SECONDS:
                self.autocomplete_queries.pop(key, None)

    def _cache_autocomplete_item(self, item: dict[str, Any]) -> str:
        self._purge_autocomplete_cache()
        token = uuid.uuid4().hex
        self.autocomplete_cache[token] = (time.monotonic(), dict(item))
        return token

    def _cache_autocomplete_query(self, query: str) -> str:
        self._purge_autocomplete_cache()
        token = uuid.uuid4().hex
        self.autocomplete_queries[token] = (time.monotonic(), query)
        return token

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
            duration = entry.get("duration")
            if duration is None or float(duration) <= 0 or float(duration) > MAX_TRACK_DURATION_SECONDS:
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
            log.warning("Music: enqueue request guild=%s requester=%s tracks=%s voice_channel=%s", guild.id, interaction.user.id, len(tracks), vc.channel.id if vc.channel else None)
            for track in tracks:
                item = dict(track)
                item["requester"] = interaction.user.id
                state["queue"].append(item)
            position = len(state["queue"])
            if not vc.is_playing() and not vc.is_paused() and state["current"] is None and not state["starting"]:
                await self._start_next(guild)
                if not vc.is_playing() and not vc.is_paused():
                    detail = state.get("last_error") or "The voice client did not enter the playing state."
                    detail_text = str(detail)
                    if "sign in to confirm" in detail_text.lower() or "login_required" in detail_text.lower():
                        detail_text = ("YouTube refused playback from the bot's server (anti-bot/login challenge). "
                                       "This is a YouTube-side restriction, not a Discord voice bug. Try a SoundCloud result or another supported source.")
                    await interaction.followup.send(
                        f"⚠️ I found the track, but its source refused playback. **Reason:** `{detail_text[:300]}`",
                        ephemeral=True,
                    )
                    return
                await self.ensure_auto_panel(interaction)
                label = f" from **{discord.utils.escape_markdown(source_label[:80])}**" if source_label else ""
                await interaction.followup.send(f"▶️ Now playing **{discord.utils.escape_markdown(state['current']['title'])}**{label}.", ephemeral=True)
            else:
                await self.ensure_auto_panel(interaction)
                label = f" from **{discord.utils.escape_markdown(source_label[:80])}**" if source_label else ""
                await interaction.followup.send(f"➕ Added **{len(tracks)}** track(s){label} to the queue. Last new position: **{position}**.", ephemeral=True)

    async def _resolve_and_play(self, guild: discord.Guild, track: dict[str, Any], seek_seconds: float = 0.0):
        state = self.get_guild_state(guild.id)
        url = track.get("webpage_url")
        if not url:
            raise ValueError("Track has no source URL")
        log.warning("Music: resolving track title=%r url=%s", track.get("title"), url)
        refreshed = await asyncio.wait_for(asyncio.to_thread(self._extract_single, url), timeout=35)
        if not refreshed:
            raise ValueError("Source did not return a playable audio stream")
        track.update(refreshed)
        if not shutil.which("ffmpeg"):
            raise RuntimeError("FFmpeg executable is missing")
        before = FFMPEG_RECONNECT
        headers = track.get("http_headers") or {}
        if headers:
            # FFmpeg's HTTP protocol expects CRLF-delimited headers. Quote the
            # complete value so spaces and punctuation survive argument parsing.
            header_blob = "".join(f"{key}: {value}\r\n" for key, value in headers.items())
            before += f" -headers {shlex.quote(header_blob)}"
        if seek_seconds > 0:
            before = f"-ss {seek_seconds:.2f} {before}"
        log.warning("Music: creating FFmpeg source guild=%s title=%r stream_host=%s headers=%s seek=%.1f", guild.id, track.get("title"), urlparse(track["stream_url"]).hostname, sorted(headers.keys()), seek_seconds)
        pcm_source = discord.FFmpegPCMAudio(
            track["stream_url"],
            before_options=before,
            options="-loglevel warning -vn -ac 2 -ar 48000",
        )
        source = AudioProbeSource(
            discord.PCMVolumeTransformer(pcm_source, volume=state["volume"]),
            guild.id,
            str(track.get("title") or "Unknown track"),
        )
        vc = guild.voice_client
        if not vc or not vc.is_connected():
            raise RuntimeError("Voice connection was lost")
        state["started_at"] = time.monotonic() - seek_seconds
        state["paused_at"] = None

        def after_playing(error: Exception | None):
            if error:
                state["last_error"] = f"Audio player error: {error}"
                log.error("Music: FFmpeg/voice audio thread failed in guild %s: %s", guild.id, error)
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
        log.warning("Music: Discord voice player started guild=%s title=%r playing=%s paused=%s", guild.id, track.get("title"), vc.is_playing(), vc.is_paused())

    async def _start_next(self, guild: discord.Guild):
        state = self.get_guild_state(guild.id)
        if state["starting"]:
            return False
        state["starting"] = True
        try:
            vc = guild.voice_client
            if not vc or not vc.is_connected():
                state["current"] = None
                state["last_error"] = "Liebe is not connected to a voice channel."
                return False
            if state["loop"] and state["current"]:
                track = state["current"]
            elif state["queue"]:
                track = state["queue"].pop(0)
                state["current"] = track
            else:
                state["current"] = None
                state["started_at"] = None
                state["paused_at"] = None
                return False
            try:
                await self._resolve_and_play(guild, track, 0.0)
                if not vc.is_playing() and not vc.is_paused():
                    raise RuntimeError("Discord voice client accepted the source but is not playing.")
                state["last_error"] = None
                return True
            except Exception as error:
                state["last_error"] = f"{type(error).__name__}: {error}"
                log.exception("Music: track start failed guild=%s title=%r", guild.id, track.get("title"))
                state["current"] = None
                state["loop"] = False
                state["started_at"] = None
                state["paused_at"] = None
                if state["queue"]:
                    # Give the next queued track a chance, without reporting
                    # the failed track as successfully started.
                    asyncio.create_task(self._start_next(guild))
                return False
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
    @app_commands.command(name="playmusic", description="Search song-only results or add a supported playlist.")
    @app_commands.describe(song="Song name, song URL (max 15 minutes), or YouTube playlist URL")
    async def play_music(self, interaction: discord.Interaction, song: str):
        log.warning("Music: /playmusic command received guild=%s user=%s", interaction.guild_id, interaction.user.id)
        if not self.get_user_voice_channel(interaction):
            log.warning("Music: request rejected because requester is not in voice (guild=%s user=%s)", interaction.guild_id, interaction.user.id)
            return await interaction.response.send_message("Join a voice channel first, then search for music.", ephemeral=True)
        voice_error = self.voice_stack_error()
        log.warning("Music: /playmusic invoked guild=%s user=%s query=%r ffmpeg=%s", interaction.guild_id, interaction.user.id, song, shutil.which("ffmpeg"))
        if voice_error:
            log.error("Music: voice stack unavailable: %s", voice_error)
            return await interaction.response.send_message(f"Music playback is not ready: {voice_error} Deploy the included Docker setup and check the host logs.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            if _is_playlist_url(song):
                title, tracks = await asyncio.wait_for(self.extract_playlist(song), timeout=45)
                if not tracks:
                    return await interaction.followup.send("I couldn't read any playable tracks from that playlist. Check that it is public or unlisted and try again.", ephemeral=True)
                await self.enqueue_tracks(interaction, tracks, already_deferred=True, source_label=title)
                return
            # Native autocomplete sends opaque tokens so long SoundCloud and
            # YouTube URLs are never truncated by Discord's 100-char value cap.
            if song.startswith("liebe-track:"):
                cached = self.autocomplete_cache.get(song.split(":", 1)[1])
                if not cached or time.monotonic() - cached[0] > AUTOCOMPLETE_CACHE_SECONDS:
                    return await interaction.followup.send("That suggestion expired. Run /playmusic again and select a fresh result.", ephemeral=True)
                await self.enqueue_tracks(interaction, [cached[1]], already_deferred=True)
                return
            if song.startswith("liebe-url:"):
                cached_url = self.autocomplete_queries.get(song.split(":", 1)[1])
                if not cached_url or time.monotonic() - cached_url[0] > AUTOCOMPLETE_CACHE_SECONDS:
                    return await interaction.followup.send("That URL suggestion expired. Paste the URL again.", ephemeral=True)
                song = cached_url[1]
            if song.startswith("liebe-search:"):
                cached_query = self.autocomplete_queries.get(song.split(":", 1)[1])
                if not cached_query or time.monotonic() - cached_query[0] > AUTOCOMPLETE_CACHE_SECONDS:
                    return await interaction.followup.send("That search suggestion expired. Run /playmusic again.", ephemeral=True)
                song = cached_query[1]
            if song.strip().startswith(("https://", "http://")):
                selected = await asyncio.wait_for(self.search_tracks(song.strip()), timeout=30)
                if not selected:
                    return await interaction.followup.send("I couldn't read that URL. Try a public song URL from YouTube Music, SoundCloud, Bandcamp or another supported source. Song results must be 15 minutes or shorter.", ephemeral=True)
                await self.enqueue_tracks(interaction, selected[:1], already_deferred=True)
                return
            tracks = await asyncio.wait_for(self.search_tracks(song), timeout=35)
        except asyncio.TimeoutError:
            return await interaction.followup.send("That search took too long. Try again with a shorter query.", ephemeral=True)
        except Exception:
            log.exception("Music search failed")
            return await interaction.followup.send("I couldn't search that track. The source may be unavailable; try another search or URL.", ephemeral=True)
        if not tracks:
            return await interaction.followup.send("No playable results found for that search.", ephemeral=True)
        lines = [
            f"**{i}.** {discord.utils.escape_markdown(track['title'])} · `{track['duration_str']}` · `{str(track.get('source') or urlparse(track.get('webpage_url', '')).hostname or 'music')[:24]}`"
            for i, track in enumerate(tracks, 1)
        ]
        view = MusicSearchView(self, interaction.user.id, interaction.guild_id, tracks)
        await interaction.followup.send(embed=discord.Embed(title="🔎 Choose a song", description="\n".join(lines), color=discord.Color.blurple()), view=view, ephemeral=True)

    @play_music.autocomplete("song")
    async def play_music_autocomplete(
        self, interaction: discord.Interaction, current: str
    ) -> list[app_commands.Choice[str]]:
        """Return immediately; provider searches run after command defer.

        Discord autocomplete interactions expire quickly (the observed 10062
        Unknown interaction). Never perform network/yt-dlp work in this hook.
        """
        query = (current or "").strip()
        if not query:
            return []
        if len(query) > 100 and query.startswith(("https://", "http://")):
            token = uuid.uuid4().hex
            self._purge_autocomplete_cache()
            self.autocomplete_queries[token] = (time.monotonic(), query)
            value = f"liebe-url:{token}"
            label = f"Use URL from {urlparse(query).hostname or 'music link'}"
        else:
            value = query
            label = f"Search songs for: {query}"
        return [app_commands.Choice(name=label[:100], value=value[:100])]

    @app_commands.guild_only()
    @app_commands.command(name="music-test", description="Play a short test tone to check Discord voice audio.")
    async def music_test(self, interaction: discord.Interaction):
        """Isolate Discord voice transport from YouTube/SoundCloud extraction."""
        if not interaction.guild or not self.get_user_voice_channel(interaction):
            return await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
        voice_error = self.voice_stack_error()
        if voice_error:
            return await interaction.response.send_message(f"Voice system unavailable: {voice_error}", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        vc = await self._ensure_voice(interaction)
        if not vc:
            return
        if vc.is_playing() or vc.is_paused():
            return await interaction.followup.send("Stop the current track before running the voice test.", ephemeral=True)
        try:
            # FFmpeg generates a harmless local tone. No external provider or URL
            # is involved, so this tests Discord voice + FFmpeg + Opus only.
            raw = discord.FFmpegPCMAudio(
                "sine=frequency=440:duration=5",
                before_options="-f lavfi",
                options="-vn -ac 2 -ar 48000",
            )
            source = AudioProbeSource(discord.PCMVolumeTransformer(raw, volume=0.35),
                                      interaction.guild.id, "local voice test tone")
            def finished(error: Exception | None):
                if error:
                    log.exception("Music: local voice test failed guild=%s: %s", interaction.guild_id, error)
                else:
                    log.warning("Music: local voice test completed guild=%s", interaction.guild_id)
            vc.play(source, after=finished)
            log.warning("Music: local voice test started guild=%s channel=%s", interaction.guild.id, vc.channel.id if vc.channel else None)
            await interaction.followup.send(
                "🔊 Playing a 5-second test tone. If you hear it, Discord voice is working and the remaining problem is the music source. If you hear nothing, check the voice transport, server mute, permissions and Render audio logs.",
                ephemeral=True,
            )
        except Exception as error:
            log.exception("Music: could not start local voice test guild=%s", interaction.guild_id)
            await interaction.followup.send(f"Voice test could not start: `{type(error).__name__}: {error}`", ephemeral=True)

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

    async def ensure_auto_panel(self, interaction: discord.Interaction) -> None:
        """Create/update one public panel in the channel where music was requested."""
        guild = interaction.guild
        channel = interaction.channel
        if not guild or channel is None or not hasattr(channel, "send"):
            return
        embed = self.build_panel_embed(guild)
        message = self.panel_messages.get(guild.id)
        if message is not None:
            try:
                await message.edit(embed=embed, view=MusicPanelView(self, guild.id))
                return
            except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                self.panel_messages.pop(guild.id, None)
        try:
            message = await channel.send(embed=embed, view=MusicPanelView(self, guild.id))
            self.panel_messages[guild.id] = message
            old_task = self.panel_tasks.get(guild.id)
            if old_task and not old_task.done():
                old_task.cancel()
            self.panel_tasks[guild.id] = asyncio.create_task(
                self._live_refresh_panel(guild.id, message)
            )
            log.info("Music: automatic panel created guild=%s channel=%s message=%s",
                     guild.id, channel.id, message.id)
        except (discord.Forbidden, discord.HTTPException) as error:
            log.warning("Music: could not create automatic panel guild=%s channel=%s: %s",
                        guild.id, getattr(channel, "id", None), error)

    @app_commands.guild_only()
    @app_commands.command(name="musicpanel", description="Open Liebe's interactive music controls.")
    async def music_panel(self, interaction: discord.Interaction):
        if not interaction.guild:
            return await interaction.response.send_message("Use this command in a server.", ephemeral=True)
        await interaction.response.send_message(embed=self.build_panel_embed(interaction.guild), view=MusicPanelView(self, interaction.guild.id), ephemeral=False)
        message = await interaction.original_response()
        self.panel_messages[interaction.guild.id] = message
        old_task = self.panel_tasks.get(interaction.guild.id)
        if old_task and not old_task.done():
            old_task.cancel()
        self.panel_tasks[interaction.guild.id] = asyncio.create_task(
            self._live_refresh_panel(interaction.guild.id, message)
        )

    async def _live_refresh_panel(self, guild_id: int, message: discord.Message):
        try:
            while True:
                await asyncio.sleep(5)
                guild = self.bot.get_guild(guild_id)
                if guild is None:
                    return
                try:
                    await message.edit(embed=self.build_panel_embed(guild))
                except discord.NotFound:
                    self.panel_messages.pop(guild_id, None)
                    return
                except discord.Forbidden:
                    log.warning("Cannot refresh music panel in guild %s: missing message permissions", guild_id)
                    return
                except discord.HTTPException as error:
                    log.debug("Music panel refresh failed in guild %s: %s", guild_id, error)
        except asyncio.CancelledError:
            return


async def setup(bot: commands.Bot):
    await bot.add_cog(MusicCog(bot))
