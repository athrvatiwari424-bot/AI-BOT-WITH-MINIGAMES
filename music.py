"""Voice music playback for Liebe.

Search is performed with yt-dlp metadata only. Audio is streamed through FFmpeg;
no audio files are stored by the bot. Voice state and queues are per-process.
"""
from __future__ import annotations

import asyncio
import logging
import shutil
from typing import Any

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
    "socket_timeout": 12,
}
FFMPEG_OPTIONS = {
    "before_options": "-reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5",
    "options": "-vn",
}
MAX_QUEUE = 100
MAX_SEARCH_RESULTS = 5


def _duration(value: Any) -> str:
    if value is None:
        return "Live / unknown"
    seconds = max(0, int(value))
    hours, rem = divmod(seconds, 3600)
    minutes, secs = divmod(rem, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _clean_track(info: dict[str, Any]) -> dict[str, Any] | None:
    stream_url = info.get("url")
    if not stream_url:
        return None
    return {
        "title": str(info.get("title") or "Unknown track")[:250],
        "stream_url": stream_url,
        "webpage_url": info.get("webpage_url") or info.get("original_url") or "",
        "thumbnail": info.get("thumbnail"),
        "duration_str": _duration(info.get("duration")),
        "duration": info.get("duration"),
        "requester": None,
    }


class MusicSearchView(discord.ui.View):
    def __init__(self, cog: "MusicCog", requester_id: int, guild_id: int, tracks: list[dict[str, Any]]):
        super().__init__(timeout=90)
        self.cog = cog
        self.requester_id = requester_id
        self.guild_id = guild_id
        self.tracks = tracks
        self.processing = False
        options = []
        for index, track in enumerate(tracks[:MAX_SEARCH_RESULTS]):
            title = track["title"][:95]
            detail = track["duration_str"][:95]
            options.append(discord.SelectOption(label=title, description=detail, value=str(index)))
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
        select = self.children[0]
        index = int(select.values[0])
        if index >= len(self.tracks):
            return await interaction.response.send_message("That search result has expired. Search again.", ephemeral=True)
        await self.cog.enqueue_track(interaction, self.tracks[index])
        try:
            await interaction.message.edit(view=self)
        except discord.HTTPException:
            pass

    async def on_timeout(self):
        for child in self.children:
            child.disabled = True


class MusicPanelView(discord.ui.View):
    def __init__(self, cog: "MusicCog", guild_id: int):
        super().__init__(timeout=900)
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
        if vc.is_playing():
            vc.pause()
        elif vc.is_paused():
            vc.resume()
        else:
            return await interaction.response.send_message("Nothing is currently playing.", ephemeral=True)
        await self.refresh(interaction)

    @discord.ui.button(emoji="⏭️", label="Skip", style=discord.ButtonStyle.secondary, row=0)
    async def skip_song(self, interaction: discord.Interaction, button: discord.ui.Button):
        vc = interaction.guild.voice_client
        if not vc or not (vc.is_playing() or vc.is_paused()):
            return await interaction.response.send_message("Nothing is playing.", ephemeral=True)
        self.cog.get_guild_state(self.guild_id)["current"] = None
        vc.stop()
        await self.refresh(interaction)

    @discord.ui.button(emoji="⏹️", label="Stop", style=discord.ButtonStyle.danger, row=0)
    async def stop_music(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        state["queue"].clear()
        state["current"] = None
        state["loop"] = False
        vc = interaction.guild.voice_client
        if vc and (vc.is_playing() or vc.is_paused()):
            vc.stop()
        await self.refresh(interaction)

    @discord.ui.button(emoji="🔁", label="Loop", style=discord.ButtonStyle.secondary, row=0)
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
        state["volume"] = min(2.0, round(state["volume"] + 0.1, 1))
        vc = interaction.guild.voice_client
        if vc and isinstance(vc.source, discord.PCMVolumeTransformer):
            vc.source.volume = state["volume"]
        await self.refresh(interaction)

    @discord.ui.button(emoji="📜", label="Queue", style=discord.ButtonStyle.success, row=1)
    async def show_queue(self, interaction: discord.Interaction, button: discord.ui.Button):
        state = self.cog.get_guild_state(self.guild_id)
        if not state["queue"]:
            return await interaction.response.send_message("The queue is empty.", ephemeral=True)
        lines = [f"**{i}.** {track['title']} · `{track['duration_str']}`" for i, track in enumerate(state["queue"][:15], 1)]
        if len(state["queue"]) > 15:
            lines.append(f"…and {len(state['queue']) - 15} more")
        await interaction.response.send_message(embed=discord.Embed(title="🎶 Up Next", description="\n".join(lines), color=discord.Color.blurple()), ephemeral=True)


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
        return self.guild_states.setdefault(guild_id, {"queue": [], "current": None, "volume": 0.5, "loop": False})

    @staticmethod
    def get_user_voice_channel(interaction: discord.Interaction):
        voice = getattr(interaction.user, "voice", None)
        return getattr(voice, "channel", None)

    def user_can_control(self, interaction: discord.Interaction) -> bool:
        vc = interaction.guild.voice_client if interaction.guild else None
        user_channel = self.get_user_voice_channel(interaction)
        return bool(vc and user_channel and vc.channel and vc.channel.id == user_channel.id)

    def build_panel_embed(self, guild: discord.Guild) -> discord.Embed:
        state = self.get_guild_state(guild.id)
        vc = guild.voice_client
        current = state["current"]
        if current and vc and (vc.is_playing() or vc.is_paused()):
            status = "⏸️ Paused" if vc.is_paused() else "▶️ Playing"
            title = current["title"]
            now_playing = f"**[{title}]({current['webpage_url']})**" if current.get("webpage_url") else f"**{title}**"
            duration = current["duration_str"]
        else:
            status, now_playing, duration = "⏹️ Idle", "Nothing playing right now.", "—"
        embed = discord.Embed(title="🎛️ Liebe Music", color=discord.Color.blurple())
        embed.add_field(name="Now Playing", value=now_playing[:1024], inline=False)
        embed.add_field(name="Status", value=status, inline=True)
        embed.add_field(name="Duration", value=duration, inline=True)
        embed.add_field(name="Volume", value=f"{int(state['volume'] * 100)}%", inline=True)
        embed.add_field(name="Loop current track", value="On" if state["loop"] else "Off", inline=True)
        embed.add_field(name="Queue", value=str(len(state["queue"])), inline=True)
        if current and current.get("thumbnail"):
            embed.set_thumbnail(url=current["thumbnail"])
        embed.set_footer(text="Use /playmusic to search. Controls work for listeners in Liebe's voice channel.")
        return embed

    @staticmethod
    def _extract_single(url: str) -> dict[str, Any] | None:
        with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info:
            return None
        if info.get("entries") is not None:
            info = next((entry for entry in info["entries"] if entry), None)
        return _clean_track(info) if info else None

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
            track = _clean_track(entry)
            if track:
                tracks.append(track)
            if len(tracks) >= MAX_SEARCH_RESULTS:
                break
        return tracks

    async def enqueue_track(self, interaction: discord.Interaction, track: dict[str, Any]):
        guild = interaction.guild
        channel = self.get_user_voice_channel(interaction)
        if not guild or not channel:
            return await interaction.response.send_message("Join a voice channel first.", ephemeral=True)
        voice_error = self.voice_stack_error()
        if voice_error:
            return await interaction.response.send_message(f"Music playback is not ready: {voice_error}", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)

        # Refresh the signed stream URL after the user chooses a result. Search
        # URLs can expire, so don't rely on the URL captured by the result menu.
        track = dict(track)
        source_url = track.get("webpage_url")
        if source_url:
            try:
                refreshed = await asyncio.wait_for(asyncio.to_thread(self._extract_single, source_url), timeout=18)
                if not refreshed:
                    return await interaction.followup.send("That result is no longer playable. Search again and choose another result.", ephemeral=True)
                track.update(refreshed)
            except Exception:
                log.exception("Could not refresh selected music stream URL")
                return await interaction.followup.send("That result expired or is no longer playable. Search again and choose another result.", ephemeral=True)

        lock = self.guild_locks.setdefault(guild.id, asyncio.Lock())
        async with lock:
            state = self.get_guild_state(guild.id)
            if len(state["queue"]) >= MAX_QUEUE:
                return await interaction.followup.send(f"The queue is full ({MAX_QUEUE} tracks maximum).", ephemeral=True)
            vc = guild.voice_client
            if vc and not vc.is_connected():
                vc = None
            if vc and vc.channel and vc.channel.id != channel.id:
                return await interaction.followup.send("Liebe is already active in another voice channel. Ask that channel to stop or disconnect first.", ephemeral=True)
            if not vc:
                permissions = channel.permissions_for(guild.me)
                if not permissions.connect or not permissions.speak:
                    return await interaction.followup.send("I need **Connect** and **Speak** permissions in that voice channel.", ephemeral=True)
                try:
                    vc = await channel.connect()
                except (discord.Forbidden, discord.HTTPException) as error:
                    log.warning("Voice connect failed in guild %s: %s", guild.id, error)
                    return await interaction.followup.send("I couldn't join that voice channel. Check my Connect/Speak permissions and try again.", ephemeral=True)
            track["requester"] = interaction.user.id
            state["queue"].append(track)
            if not vc.is_playing() and not vc.is_paused() and state["current"] is None:
                self.play_next(guild)
                await interaction.followup.send(f"▶️ Starting **{track['title']}** · `{track['duration_str']}`", ephemeral=True)
            else:
                await interaction.followup.send(f"➕ Added to queue at position **{len(state['queue'])}**: **{track['title']}**", ephemeral=True)

    def play_next(self, guild: discord.Guild):
        state = self.get_guild_state(guild.id)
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
            return
        if not shutil.which("ffmpeg"):
            log.error("FFmpeg executable is missing; cannot start music playback.")
            state["current"] = None
            return
        try:
            source = discord.PCMVolumeTransformer(discord.FFmpegPCMAudio(track["stream_url"], **FFMPEG_OPTIONS), volume=state["volume"])
            def after_playing(error: Exception | None):
                if error:
                    log.warning("Playback ended with an audio error in guild %s: %s", guild.id, error)
                    state["loop"] = False
                    state["current"] = None
                try:
                    asyncio.run_coroutine_threadsafe(self._advance(guild), self.bot.loop)
                except RuntimeError:
                    log.debug("Event loop already closed while advancing music in guild %s", guild.id)
            vc.play(source, after=after_playing)
        except Exception as error:
            log.exception("Could not start playback in guild %s", guild.id)
            state["current"] = None
            if state["queue"]:
                asyncio.create_task(self._advance(guild))

    async def _advance(self, guild: discord.Guild):
        await asyncio.sleep(0.15)
        self.play_next(guild)

    @app_commands.guild_only()
    @app_commands.command(name="playmusic", description="Search for a song, choose a result, and play it in your voice channel.")
    @app_commands.describe(song="Song name or supported video URL")
    async def play_music(self, interaction: discord.Interaction, song: str):
        if not self.get_user_voice_channel(interaction):
            return await interaction.response.send_message("Join a voice channel first, then search for music.", ephemeral=True)
        voice_error = self.voice_stack_error()
        if voice_error:
            return await interaction.response.send_message(f"Music playback is not ready: {voice_error} Deploy the included Docker setup and check the host logs.", ephemeral=True)
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            tracks = await asyncio.wait_for(self.search_tracks(song), timeout=25)
        except asyncio.TimeoutError:
            return await interaction.followup.send("That search took too long. Try a shorter query.", ephemeral=True)
        except Exception:
            log.exception("Music search failed")
            return await interaction.followup.send("I couldn't search that track. The source may be unavailable; try another search or URL.", ephemeral=True)
        if not tracks:
            return await interaction.followup.send("No playable results found for that search.", ephemeral=True)
        lines = [f"**{i}.** {track['title']} · `{track['duration_str']}`" for i, track in enumerate(tracks, 1)]
        view = MusicSearchView(self, interaction.user.id, interaction.guild_id, tracks)
        await interaction.followup.send(embed=discord.Embed(title="🔎 Choose a song", description="\n".join(lines), color=discord.Color.blurple()), view=view, ephemeral=True)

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
        await interaction.response.send_message(embed=self.build_panel_embed(interaction.guild), view=MusicPanelView(self, interaction.guild.id), ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(MusicCog(bot))
