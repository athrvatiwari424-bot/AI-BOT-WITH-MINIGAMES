"""Carl-bot-style message, command, moderation and update logging for Liebe."""
from datetime import datetime, timezone
import re
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

DB = "bot_data.db"
BOT_VERSION = "Liebe Bot V1.04 Community MessageLogFix"
BOT_UPDATE_SUMMARY = "Added selectable music search, supported playlist queueing, playback controls, personal temporary voice rooms, and a unified control panel; fixed reserved logging callback names; and included voice/FFmpeg deployment setup."
GAME_COMMANDS = {
    "games", "moregames", "tictactoe", "connect4", "highlow", "profile", "achievements", "serverstats",
    "rockpaperscissors", "hangman", "wordscramble", "trivia", "emojidecode", "chess", "checkers",
    "battleship", "wordle", "2048", "minesweeper", "ludo", "snakesandladders", "memorymatch",
    "whowas", "wouldyourather", "reactionspeed", "typingrace", "numberrace", "mathbattle", "wordchain",
    "sentencebuilding", "geographyquiz", "moviequiz", "animequiz", "flagguess", "riddlebattle",
    "quizbattle", "mafia", "werewolf", "uno", "blackjack", "dotsandboxes", "guessnumber",
}


def admin_only():
    async def predicate(interaction: discord.Interaction):
        return bool(interaction.guild and isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator)
    return app_commands.check(predicate)


def timestamp_text():
    return datetime.now(timezone.utc).strftime("%d %B %Y • %H:%M UTC")


class LoggingSystem(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.message_cache: dict[int, dict] = {}
        self.logged_message_ids: set[int] = set()

    async def cog_load(self):
        async with aiosqlite.connect(DB) as db:
            await db.execute("""CREATE TABLE IF NOT EXISTS liebe_log_settings (
                guild_id INTEGER PRIMARY KEY, message_log INTEGER, mod_log INTEGER, bot_log INTEGER,
                update_enabled INTEGER NOT NULL DEFAULT 0, last_version TEXT
            )""")
            await db.commit()

    async def _settings(self, guild_id):
        async with aiosqlite.connect(DB) as db:
            cur = await db.execute("SELECT message_log,mod_log,bot_log,update_enabled,last_version FROM liebe_log_settings WHERE guild_id=?", (guild_id,))
            return await cur.fetchone()

    async def _save(self, guild_id, column, value):
        if column not in {"message_log", "mod_log", "bot_log", "update_enabled"}:
            raise ValueError("Invalid log setting")
        async with aiosqlite.connect(DB) as db:
            await db.execute("INSERT OR IGNORE INTO liebe_log_settings(guild_id) VALUES(?)", (guild_id,))
            await db.execute(f"UPDATE liebe_log_settings SET {column}=? WHERE guild_id=?", (value, guild_id))
            await db.commit()

    def _channel(self, guild, channel_id):
        channel = guild.get_channel(channel_id) if channel_id else None
        return channel if isinstance(channel, discord.TextChannel) else None

    async def _send_log(self, guild, channel_id, embed):
        channel = self._channel(guild, channel_id)
        if not channel:
            return False
        try:
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
            return True
        except discord.HTTPException:
            return False

    def _base_embed(self, title, color=discord.Color.blurple()):
        embed = discord.Embed(title=title, color=color, timestamp=datetime.now(timezone.utc))
        embed.set_footer(text=f"Liebe Logs • {timestamp_text()}")
        return embed

    def _message_snapshot(self, message: discord.Message):
        attachments = [f"{a.filename} ({a.url})" for a in getattr(message, "attachments", [])]
        embeds = []
        for item in getattr(message, "embeds", [])[:5]:
            if item.url:
                embeds.append(item.url)
            if item.title:
                embeds.append(item.title[:150])
        forwarded = []
        for snap in getattr(message, "message_snapshots", []) or []:
            content = getattr(snap, "content", "") or ""
            if content:
                forwarded.append(content[:700])
            for attachment in getattr(snap, "attachments", []) or []:
                forwarded.append(f"Forwarded attachment: {getattr(attachment, 'filename', 'file')} ({getattr(attachment, 'url', '')})")
        return {
            "guild_id": message.guild.id if message.guild else None,
            "channel_id": message.channel.id,
            "author_id": message.author.id,
            "author": str(message.author),
            "author_is_bot": bool(message.author.bot),
            "content": message.content or "[No text content]",
            "attachments": attachments,
            "embeds": embeds,
            "forwarded": forwarded,
            "created_at": message.created_at,
            "jump_url": message.jump_url,
        }

    def _cache(self, message):
        if not message.guild:
            return
        self.message_cache[message.id] = self._message_snapshot(message)
        if len(self.message_cache) > 3000:
            for key in list(self.message_cache)[:500]:
                self.message_cache.pop(key, None)

    async def _log_message(self, guild, snap, title="🗑️ Message Deleted", color=discord.Color.red()):
        """Send one compact delete record; bot-generated messages are ignored upstream."""
        settings = await self._settings(guild.id)
        if not settings or not settings[0]:
            return
        channel_id = snap.get("channel_id")
        channel = guild.get_channel(channel_id) if channel_id else None
        channel_link = f"https://discord.com/channels/{guild.id}/{channel_id}" if channel_id else "Unknown channel"
        content = (snap.get("content") or "[No text content]").strip()
        if len(content) > 3500:
            content = content[:3500] + "… [truncated]"
        embed = self._base_embed("🗑️ Message Deleted", discord.Color.red())
        embed.description = f"**Channel:** {channel.mention if channel else 'Unknown'} ([open channel]({channel_link}))\n**Deleted message:**\n{content or '[No text content]'}"
        author = snap.get("author") or "Unknown author"
        author_id = snap.get("author_id")
        if author_id and author_id != "unknown":
            embed.set_author(name=f"{author} · {author_id}")
        if snap.get("created_at"):
            embed.add_field(name="Sent", value=f"<t:{int(snap['created_at'].timestamp())}:R>", inline=True)
        # Attachments are shown as direct links, without dumping unrelated embed metadata.
        attachments = snap.get("attachments") or []
        if attachments:
            embed.add_field(name="Deleted attachments", value="\n".join(attachments)[:1000], inline=False)
        await self._send_log(guild, settings[0], embed)

    async def _command_log(self, interaction=None, ctx=None, error=None):
        if interaction:
            guild = interaction.guild
            user = interaction.user
            command = interaction.command.qualified_name if interaction.command else "unknown"
            channel = interaction.channel
        else:
            guild = ctx.guild
            user = ctx.author
            command = ctx.command.qualified_name if ctx.command else "unknown"
            channel = ctx.channel
        if not guild or command.split()[0].lower() in GAME_COMMANDS:
            return
        settings = await self._settings(guild.id)
        if not settings:
            return
        embed = self._base_embed("⚙️ Command Error" if error else "⚙️ Command Used", discord.Color.red() if error else discord.Color.orange())
        embed.add_field(name="Command", value=f"`{command}`", inline=True)
        embed.add_field(name="Used by", value=f"{user} (`{user.id}`)", inline=True)
        embed.add_field(name="Channel", value=getattr(channel, "mention", "Unknown"), inline=True)
        if error:
            safe_error = re.sub(r"(?i)(token|api[_ -]?key|authorization)\s*[:=]\s*\S+", r"\1=[redacted]", str(error))
            embed.add_field(name="Error", value=safe_error[:900], inline=False)
        await self._send_log(guild, settings[1], embed)
        if command.split()[0].lower() == "echo" and settings[2]:
            bot_embed = self._base_embed("📢 Echo Command Used", discord.Color.blurple())
            bot_embed.add_field(name="Used by", value=f"{user} (`{user.id}`)", inline=True)
            bot_embed.add_field(name="Channel", value=getattr(channel, "mention", "Unknown"), inline=True)
            await self._send_log(guild, settings[2], bot_embed)

    @app_commands.guild_only()
    @app_commands.command(name="message-log", description="Set the channel for deleted and edited message logs")
    @admin_only()
    async def message_log(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if not channel.permissions_for(interaction.guild.me).send_messages or not channel.permissions_for(interaction.guild.me).embed_links:
            return await interaction.response.send_message("I need Send Messages and Embed Links in that channel.", ephemeral=True)
        await self._save(interaction.guild_id, "message_log", channel.id)
        await interaction.response.send_message(f"✅ Message logs will be sent to {channel.mention}.", ephemeral=True)

    @app_commands.guild_only()
    @app_commands.command(name="mod-log", description="Set the channel for moderation, audit, channel, role and command logs")
    @admin_only()
    async def mod_log(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if not channel.permissions_for(interaction.guild.me).send_messages or not channel.permissions_for(interaction.guild.me).embed_links:
            return await interaction.response.send_message("I need Send Messages and Embed Links in that channel.", ephemeral=True)
        await self._save(interaction.guild_id, "mod_log", channel.id)
        await interaction.response.send_message(f"✅ Moderation, audit, channel, role and command logs will be sent to {channel.mention}.", ephemeral=True)

    @app_commands.guild_only()
    @app_commands.command(name="bot-log", description="Set the channel for bot-specific activity such as echo usage")
    @admin_only()
    async def configure_bot_log(self, interaction: discord.Interaction, channel: discord.TextChannel):
        if not channel.permissions_for(interaction.guild.me).send_messages or not channel.permissions_for(interaction.guild.me).embed_links:
            return await interaction.response.send_message("I need Send Messages and Embed Links in that channel.", ephemeral=True)
        await self._save(interaction.guild_id, "bot_log", channel.id)
        await interaction.response.send_message(f"✅ Bot activity logs will be sent to {channel.mention}.", ephemeral=True)

    @app_commands.guild_only()
    @app_commands.command(name="bot-update-log", description="Enable or disable automatic Liebe update posts in this mod-log channel")
    @app_commands.describe(enabled="Whether automatic bot update announcements should be enabled")
    @admin_only()
    async def configure_bot_update_log(self, interaction: discord.Interaction, enabled: bool = True):
        settings = await self._settings(interaction.guild_id)
        if not settings or not settings[1] or settings[1] != interaction.channel_id:
            return await interaction.response.send_message("Run `/bot-update-log` inside the channel configured with `/mod-log`.", ephemeral=True)
        await self._save(interaction.guild_id, "update_enabled", int(enabled))
        state = "enabled" if enabled else "disabled"
        await interaction.response.send_message(f"✅ Automatic Liebe update announcements are now **{state}** in this mod-log channel.", ephemeral=True)

    @commands.Cog.listener()
    async def on_ready(self):
        for guild in self.bot.guilds:
            settings = await self._settings(guild.id)
            if not settings or not settings[3] or not settings[1] or settings[4] == BOT_VERSION:
                continue
            embed = self._base_embed("🚀 Liebe Bot Updated", discord.Color.green())
            embed.description = f"Liebe is now running **{BOT_VERSION}**.\n\n**What changed:** {BOT_UPDATE_SUMMARY}"
            sent = await self._send_log(guild, settings[1], embed)
            if not sent:
                continue
            async with aiosqlite.connect(DB) as db:
                await db.execute("UPDATE liebe_log_settings SET last_version=? WHERE guild_id=?", (BOT_VERSION, guild.id))
                await db.commit()

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.author.bot:
            return
        self._cache(message)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        # Message-log is intentionally delete-only. Logging every edit caused
        # bot embeds/panels that refresh periodically to flood the log channel.
        if payload.guild_id is None:
            return
        cached = payload.cached_message
        if cached and not cached.author.bot:
            self._cache(cached)
        before = self.message_cache.get(payload.message_id)
        if before and "content" in (payload.data or {}):
            before["content"] = (payload.data or {}).get("content") or "[No text content]"

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        if payload.guild_id is None or payload.message_id in self.logged_message_ids:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if not guild:
            return
        cached = payload.cached_message
        snap = self._message_snapshot(cached) if cached and not cached.author.bot else self.message_cache.get(payload.message_id)
        self.message_cache.pop(payload.message_id, None)
        if not snap or snap.get("author_is_bot"):
            return
        self.logged_message_ids.add(payload.message_id)
        if len(self.logged_message_ids) > 5000:
            self.logged_message_ids.clear()
        await self._log_message(guild, snap)

    @commands.Cog.listener()
    async def on_app_command_completion(self, interaction: discord.Interaction, command: app_commands.Command):
        await self._command_log(interaction=interaction)

    @commands.Cog.listener()
    async def on_app_command_error(self, interaction: discord.Interaction, error: app_commands.AppCommandError):
        await self._command_log(interaction=interaction, error=error)

    @commands.Cog.listener()
    async def on_command_completion(self, ctx: commands.Context):
        await self._command_log(ctx=ctx)

    @commands.Cog.listener()
    async def on_command_error(self, ctx: commands.Context, error: commands.CommandError):
        await self._command_log(ctx=ctx, error=error)


    async def _find_audit_actor(self, guild, action, target_id=None):
        """Best-effort actor lookup. Requires the bot's View Audit Log permission."""
        try:
            async for entry in guild.audit_logs(limit=8, action=action):
                target = getattr(entry, "target", None)
                if target_id is not None and getattr(target, "id", None) != target_id:
                    continue
                age = (discord.utils.utcnow() - entry.created_at).total_seconds()
                if age <= 20:
                    return entry.user, entry.reason
        except (discord.Forbidden, discord.HTTPException, AttributeError):
            return None, None
        return None, None

    async def _mod_event(self, guild, title, description, action=None, target_id=None, color=None):
        """Write a guild/audit event to the configured mod-log channel."""
        settings = await self._settings(guild.id)
        if not settings or not settings[1]:
            return
        actor, reason = (None, None)
        if action is not None:
            actor, reason = await self._find_audit_actor(guild, action, target_id)
        embed = self._base_embed(title, color or discord.Color.orange())
        embed.description = description[:4000]
        if actor:
            embed.add_field(name="Actor", value=f"{actor} (`{actor.id}`)", inline=True)
        else:
            embed.add_field(name="Actor", value="Unknown (check View Audit Log permission)", inline=True)
        if reason:
            embed.add_field(name="Reason", value=str(reason)[:900], inline=False)
        await self._send_log(guild, settings[1], embed)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        await self._mod_event(channel.guild, "📁 Channel Created", f"**Channel:** {channel.mention if hasattr(channel, 'mention') else channel.name}\n**Type:** {type(channel).__name__}\n**ID:** `{channel.id}`", discord.AuditLogAction.channel_create, channel.id, discord.Color.green())

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        await self._mod_event(channel.guild, "🗑️ Channel Deleted", f"**Channel:** `#{channel.name}`\n**Type:** {type(channel).__name__}\n**ID:** `{channel.id}`", discord.AuditLogAction.channel_delete, channel.id, discord.Color.red())

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        changes = []
        for attr, label in (("name", "Name"), ("topic", "Topic"), ("category_id", "Category"), ("slowmode_delay", "Slowmode"), ("nsfw", "NSFW"), ("bitrate", "Bitrate"), ("user_limit", "User limit")):
            old, new = getattr(before, attr, None), getattr(after, attr, None)
            if old != new and (old is not None or new is not None):
                changes.append(f"**{label}:** `{old}` → `{new}`")
        if before.overwrites != after.overwrites:
            changes.append("**Permissions/overwrites:** changed")
        if not changes:
            changes.append("Channel settings changed")
        await self._mod_event(after.guild, "✏️ Channel Updated", f"**Channel:** {after.mention if hasattr(after, 'mention') else after.name}\n" + "\n".join(changes), discord.AuditLogAction.channel_update, after.id)

    @commands.Cog.listener()
    async def on_guild_role_create(self, role):
        await self._mod_event(role.guild, "🟢 Role Created", f"**Role:** {role.mention} (`{role.name}`)\n**ID:** `{role.id}`", discord.AuditLogAction.role_create, role.id, discord.Color.green())

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role):
        await self._mod_event(role.guild, "🔴 Role Deleted", f"**Role:** `{role.name}`\n**ID:** `{role.id}`", discord.AuditLogAction.role_delete, role.id, discord.Color.red())

    @commands.Cog.listener()
    async def on_guild_role_update(self, before, after):
        changes = []
        for attr, label in (("name", "Name"), ("colour", "Colour"), ("hoist", "Displayed separately"), ("mentionable", "Mentionable"), ("permissions", "Permissions")):
            if getattr(before, attr) != getattr(after, attr):
                changes.append(f"**{label}:** changed")
        if changes:
            await self._mod_event(after.guild, "✏️ Role Updated", f"**Role:** {after.mention} (`{after.name}`)\n" + "\n".join(changes), discord.AuditLogAction.role_update, after.id)

    @commands.Cog.listener()
    async def on_member_update(self, before, after):
        if before.roles != after.roles:
            old_ids, new_ids = {r.id for r in before.roles}, {r.id for r in after.roles}
            added = [r.mention for r in after.roles if r.id not in old_ids]
            removed = [r.name for r in before.roles if r.id not in new_ids]
            parts = []
            if added: parts.append("**Added:** " + ", ".join(added))
            if removed: parts.append("**Removed:** " + ", ".join(f"`{n}`" for n in removed))
            await self._mod_event(after.guild, "🎭 Member Roles Updated", f"**Member:** {after.mention} (`{after.id}`)\n" + "\n".join(parts), discord.AuditLogAction.member_role_update, after.id)
        if before.nick != after.nick:
            await self._mod_event(after.guild, "✏️ Nickname Changed", f"**Member:** {after.mention}\n**Before:** `{before.nick or before.name}`\n**After:** `{after.nick or after.name}`", discord.AuditLogAction.member_update, after.id)
        if before.communication_disabled_until != after.communication_disabled_until:
            state = after.communication_disabled_until
            value = f"<t:{int(state.timestamp())}:F>" if state else "Timeout removed"
            await self._mod_event(after.guild, "⏱️ Member Timeout Updated", f"**Member:** {after.mention} (`{after.id}`)\n**New state:** {value}", discord.AuditLogAction.member_update, after.id, discord.Color.red() if state else discord.Color.green())

    @commands.Cog.listener()
    async def on_member_ban(self, guild, user):
        await self._mod_event(guild, "🔨 Member Banned", f"**User:** {user} (`{user.id}`)", discord.AuditLogAction.ban, user.id, discord.Color.red())

    @commands.Cog.listener()
    async def on_member_unban(self, guild, user):
        await self._mod_event(guild, "♻️ Member Unbanned", f"**User:** {user} (`{user.id}`)", discord.AuditLogAction.unban, user.id, discord.Color.green())

    @commands.Cog.listener()
    async def on_thread_create(self, thread):
        await self._mod_event(thread.guild, "🧵 Thread Created", f"**Thread:** {thread.mention}\n**ID:** `{thread.id}`", discord.AuditLogAction.thread_create, thread.id, discord.Color.green())

    @commands.Cog.listener()
    async def on_thread_delete(self, thread):
        await self._mod_event(thread.guild, "🧵 Thread Deleted", f"**Thread:** `{thread.name}`\n**ID:** `{thread.id}`", discord.AuditLogAction.thread_delete, thread.id, discord.Color.red())

    @commands.Cog.listener()
    async def on_thread_update(self, before, after):
        if before.name != after.name or before.archived != after.archived or before.locked != after.locked:
            await self._mod_event(after.guild, "🧵 Thread Updated", f"**Thread:** {after.mention}\n**Name:** `{before.name}` → `{after.name}`\n**Archived:** `{before.archived}` → `{after.archived}`\n**Locked:** `{before.locked}` → `{after.locked}`", discord.AuditLogAction.thread_update, after.id)

    @commands.Cog.listener()
    async def on_webhooks_update(self, channel):
        await self._mod_event(channel.guild, "🔗 Webhooks Updated", f"**Channel:** {channel.mention}\nWebhook configuration changed. Check the audit log for the exact webhook action.", None, None)

    @commands.Cog.listener()
    async def on_guild_update(self, before, after):
        changes = []
        for attr, label in (("name", "Server name"), ("description", "Description"), ("verification_level", "Verification level"), ("explicit_content_filter", "Content filter"), ("default_notifications", "Default notifications")):
            if getattr(before, attr, None) != getattr(after, attr, None):
                changes.append(f"**{label}:** `{getattr(before, attr, None)}` → `{getattr(after, attr, None)}`")
        if changes:
            await self._mod_event(after, "⚙️ Server Settings Updated", "\n".join(changes), discord.AuditLogAction.guild_update, after.id)


    @commands.Cog.listener()
    async def on_member_remove(self, member):
        # Discord emits member_remove for both voluntary leaves and kicks.
        # Audit-log lookup distinguishes a kick when permission/history allows.
        actor, reason = await self._find_audit_actor(member.guild, discord.AuditLogAction.kick, member.id)
        if actor:
            await self._mod_event(member.guild, "👢 Member Kicked", f"**Member:** {member} (`{member.id}`)", discord.AuditLogAction.kick, member.id, discord.Color.red())

    @commands.Cog.listener()
    async def on_invite_create(self, invite):
        await self._mod_event(invite.guild, "🔗 Invite Created", f"**Code:** `{invite.code}`\n**Channel:** {invite.channel.mention if invite.channel else 'Unknown'}\n**Uses limit:** `{invite.max_uses}` · **Expires:** `{invite.max_age}` seconds", discord.AuditLogAction.invite_create, None, discord.Color.green())

    @commands.Cog.listener()
    async def on_invite_delete(self, invite):
        if invite.guild:
            await self._mod_event(invite.guild, "🔗 Invite Deleted", f"**Code:** `{invite.code}`\n**Channel:** {invite.channel.mention if invite.channel else 'Unknown'}", discord.AuditLogAction.invite_delete, None, discord.Color.red())

    @commands.Cog.listener()
    async def on_guild_emojis_update(self, guild, before, after):
        old = {e.id: e for e in before}; new = {e.id: e for e in after}
        for eid in new.keys() - old.keys():
            await self._mod_event(guild, "😀 Emoji Created", f"**Emoji:** {new[eid]} (`{eid}`)", discord.AuditLogAction.emoji_create, eid, discord.Color.green())
        for eid in old.keys() - new.keys():
            await self._mod_event(guild, "🗑️ Emoji Deleted", f"**Emoji:** `{old[eid].name}` (`{eid}`)", discord.AuditLogAction.emoji_delete, eid, discord.Color.red())
        for eid in old.keys() & new.keys():
            if old[eid].name != new[eid].name or old[eid].animated != new[eid].animated:
                await self._mod_event(guild, "✏️ Emoji Updated", f"**Before:** `{old[eid].name}`\n**After:** `{new[eid].name}`", discord.AuditLogAction.emoji_update, eid)

    @commands.Cog.listener()
    async def on_guild_stickers_update(self, guild, before, after):
        old = {st.id: st for st in before}; new = {st.id: st for st in after}
        for sid in new.keys() - old.keys():
            await self._mod_event(guild, "🏷️ Sticker Created", f"**Sticker:** `{new[sid].name}` (`{sid}`)", discord.AuditLogAction.sticker_create, sid, discord.Color.green())
        for sid in old.keys() - new.keys():
            await self._mod_event(guild, "🗑️ Sticker Deleted", f"**Sticker:** `{old[sid].name}` (`{sid}`)", discord.AuditLogAction.sticker_delete, sid, discord.Color.red())


async def setup(bot: commands.Bot):
    await bot.add_cog(LoggingSystem(bot))
