"""Personal temporary voice rooms for Liebe.

Each member can own one temporary room per server. Room ownership is persisted
in SQLite so the owner controls survive bot restarts. Empty rooms are deleted.
"""
from __future__ import annotations

import asyncio
import logging

import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands

log = logging.getLogger("liebe.voice_rooms")
DB_PATH = "bot_data.db"
CATEGORY_NAME = "Liebe · Temporary Voice"


class RenameRoomModal(discord.ui.Modal, title="Rename your voice room"):
    name = discord.ui.TextInput(label="New room name", placeholder="My private room", min_length=1, max_length=90)

    def __init__(self, cog: "VoiceRoomsCog", channel_id: int):
        super().__init__(timeout=180)
        self.cog = cog
        self.channel_id = channel_id

    async def on_submit(self, interaction: discord.Interaction):
        channel = interaction.guild.get_channel(self.channel_id) if interaction.guild else None
        if not isinstance(channel, discord.VoiceChannel):
            return await interaction.response.send_message("That temporary room no longer exists.", ephemeral=True)
        if not await self.cog.can_manage_room(interaction, channel):
            return await interaction.response.send_message("Only the room owner or a server Administrator can rename it.", ephemeral=True)
        try:
            await channel.edit(name=str(self.name).strip(), reason=f"Temporary room renamed by {interaction.user}")
            await interaction.response.send_message(f"Room renamed to **{channel.name}**.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("I need Manage Channels permission to rename this room.", ephemeral=True)
        except discord.HTTPException:
            await interaction.response.send_message("Discord couldn't rename the room. Try again in a moment.", ephemeral=True)


class RoomLimitModal(discord.ui.Modal, title="Set voice room user limit"):
    limit = discord.ui.TextInput(label="User limit (0 = unlimited)", placeholder="0", min_length=1, max_length=2, default="0")

    def __init__(self, cog: "VoiceRoomsCog", channel_id: int):
        super().__init__(timeout=180)
        self.cog = cog
        self.channel_id = channel_id

    async def on_submit(self, interaction: discord.Interaction):
        channel = interaction.guild.get_channel(self.channel_id) if interaction.guild else None
        if not isinstance(channel, discord.VoiceChannel):
            return await interaction.response.send_message("That temporary room no longer exists.", ephemeral=True)
        if not await self.cog.can_manage_room(interaction, channel):
            return await interaction.response.send_message("Only the room owner or a server Administrator can change its limit.", ephemeral=True)
        try:
            value = int(str(self.limit).strip())
            if value < 0 or value > 99:
                raise ValueError
        except ValueError:
            return await interaction.response.send_message("Enter a whole number from 0 to 99. Use 0 for unlimited.", ephemeral=True)
        try:
            await channel.edit(user_limit=value, reason=f"Temporary room limit changed by {interaction.user}")
            await interaction.response.send_message(f"User limit set to **{'Unlimited' if value == 0 else value}**.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("I need Manage Channels permission to change this room.", ephemeral=True)
        except discord.HTTPException:
            await interaction.response.send_message("Discord couldn't update the room. Try again in a moment.", ephemeral=True)


class VoiceRoomPanel(discord.ui.View):
    def __init__(self, cog: "VoiceRoomsCog"):
        super().__init__(timeout=1800)
        self.cog = cog

    async def _owned_room(self, interaction: discord.Interaction) -> discord.VoiceChannel | None:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            return None
        # Owners can manage their own room from the panel even if they are not
        # currently connected to it. Administrators can manage a temp room
        # while connected to that room, but never an ordinary server VC here.
        owned = await self.cog.get_user_room(interaction.guild.id, interaction.user.id)
        if owned:
            return owned
        current = getattr(interaction.user.voice, "channel", None) if interaction.user.voice else None
        if isinstance(current, discord.VoiceChannel) and interaction.user.guild_permissions.administrator:
            return current if await self.cog.get_owner(current.id) is not None else None
        return None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if not interaction.guild or not isinstance(interaction.user, discord.Member):
            await interaction.response.send_message("Use this panel inside a server.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Create My VC", emoji="➕", style=discord.ButtonStyle.success, row=0)
    async def create_room(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.create_personal_room(interaction)

    @discord.ui.button(label="Lock Room", emoji="🔒", style=discord.ButtonStyle.primary, row=0)
    async def lock_room(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = await self._owned_room(interaction)
        if not channel:
            return await interaction.response.send_message("Join your own Liebe temporary VC first. This panel won't lock someone else's channel.", ephemeral=True)
        everyone = channel.guild.default_role
        owner = channel.guild.get_member(await self.cog.get_owner(channel.id))
        try:
            await channel.set_permissions(everyone, connect=False, reason="Temporary room locked by owner")
            if owner:
                await channel.set_permissions(owner, view_channel=True, connect=True, speak=True, reason="Keep room owner access")
            await interaction.response.send_message("🔒 Your room is locked. Other members cannot join; you and server Administrators retain access.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("I need Manage Channels permission to lock this room.", ephemeral=True)

    @discord.ui.button(label="Unlock Room", emoji="🔓", style=discord.ButtonStyle.secondary, row=0)
    async def unlock_room(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = await self._owned_room(interaction)
        if not channel:
            return await interaction.response.send_message("Join your own Liebe temporary VC first.", ephemeral=True)
        try:
            await channel.set_permissions(channel.guild.default_role, view_channel=True, connect=True, reason="Temporary room unlocked by owner")
            await interaction.response.send_message("🔓 Your room is visible and open to members allowed by the category/server permissions.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("I need Manage Channels permission to unlock this room.", ephemeral=True)

    @discord.ui.button(label="Hide Room", emoji="🙈", style=discord.ButtonStyle.secondary, row=1)
    async def hide_room(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = await self._owned_room(interaction)
        if not channel:
            return await interaction.response.send_message("Join your own Liebe temporary VC first.", ephemeral=True)
        owner_id = await self.cog.get_owner(channel.id)
        owner = channel.guild.get_member(owner_id) if owner_id else None
        try:
            await channel.set_permissions(channel.guild.default_role, view_channel=False, connect=False, reason="Temporary room hidden by owner")
            if owner:
                await channel.set_permissions(owner, view_channel=True, connect=True, speak=True, reason="Keep room owner access")
            await interaction.response.send_message("🙈 Your room is hidden from @everyone. You and server Administrators can still access it.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("I need Manage Channels permission to hide this room.", ephemeral=True)

    @discord.ui.button(label="Show Room", emoji="👀", style=discord.ButtonStyle.secondary, row=1)
    async def show_room(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = await self._owned_room(interaction)
        if not channel:
            return await interaction.response.send_message("Join your own Liebe temporary VC first.", ephemeral=True)
        try:
            await channel.set_permissions(channel.guild.default_role, view_channel=True, reason="Temporary room shown by owner")
            await interaction.response.send_message("👀 Your room is visible again. Its connect permission is unchanged.", ephemeral=True)
        except discord.Forbidden:
            await interaction.response.send_message("I need Manage Channels permission to show this room.", ephemeral=True)

    @discord.ui.button(label="Rename", emoji="✏️", style=discord.ButtonStyle.secondary, row=1)
    async def rename_room(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = await self._owned_room(interaction)
        if not channel:
            return await interaction.response.send_message("Join your own Liebe temporary VC first.", ephemeral=True)
        await interaction.response.send_modal(RenameRoomModal(self.cog, channel.id))

    @discord.ui.button(label="User Limit", emoji="👥", style=discord.ButtonStyle.secondary, row=2)
    async def user_limit(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = await self._owned_room(interaction)
        if not channel:
            return await interaction.response.send_message("Join your own Liebe temporary VC first.", ephemeral=True)
        await interaction.response.send_modal(RoomLimitModal(self.cog, channel.id))

    @discord.ui.button(label="Delete My VC", emoji="🗑️", style=discord.ButtonStyle.danger, row=2)
    async def delete_room(self, interaction: discord.Interaction, button: discord.ui.Button):
        channel = await self._owned_room(interaction)
        if not channel:
            return await interaction.response.send_message("Join your own Liebe temporary VC first.", ephemeral=True)
        deleted = await self.cog.delete_room(channel, "Room deleted by owner")
        if deleted:
            await interaction.response.send_message("Your temporary voice room has been deleted.", ephemeral=True)
        else:
            await interaction.response.send_message("I couldn't delete the room. Check my Manage Channels permission and try again.", ephemeral=True)


class VoiceRoomsCog(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot
        self.creation_locks: dict[tuple[int, int], asyncio.Lock] = {}

    async def initialize(self):
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS temp_voice_rooms (
                    guild_id INTEGER NOT NULL,
                    channel_id INTEGER PRIMARY KEY,
                    owner_id INTEGER NOT NULL,
                    created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                    UNIQUE(guild_id, owner_id)
                )
            """)
            await db.commit()

    async def get_owner(self, channel_id: int) -> int | None:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT owner_id FROM temp_voice_rooms WHERE channel_id=?", (channel_id,)) as cursor:
                row = await cursor.fetchone()
        return int(row[0]) if row else None

    async def get_user_room(self, guild_id: int, owner_id: int) -> discord.VoiceChannel | None:
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT channel_id FROM temp_voice_rooms WHERE guild_id=? AND owner_id=?", (guild_id, owner_id)) as cursor:
                row = await cursor.fetchone()
        if not row:
            return None
        channel = self.bot.get_channel(int(row[0]))
        if isinstance(channel, discord.VoiceChannel):
            return channel
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM temp_voice_rooms WHERE channel_id=?", (int(row[0]),))
            await db.commit()
        return None

    async def can_manage_room(self, interaction: discord.Interaction, channel: discord.VoiceChannel) -> bool:
        if not isinstance(interaction.user, discord.Member):
            return False
        owner_id = await self.get_owner(channel.id)
        return owner_id is not None and (owner_id == interaction.user.id or interaction.user.guild_permissions.administrator)

    async def delete_room(self, channel: discord.VoiceChannel, reason: str) -> bool:
        category = channel.category
        try:
            await channel.delete(reason=reason)
        except discord.NotFound:
            pass
        except (discord.Forbidden, discord.HTTPException) as error:
            log.warning("Could not delete temporary room %s: %s", channel.id, error)
            return False
        async with aiosqlite.connect(DB_PATH) as db:
            await db.execute("DELETE FROM temp_voice_rooms WHERE channel_id=?", (channel.id,))
            await db.commit()
        if category and category.name == CATEGORY_NAME and not category.channels:
            try:
                await category.delete(reason="Liebe temporary voice category is empty")
            except (discord.Forbidden, discord.HTTPException):
                pass
        return True

    async def create_personal_room(self, interaction: discord.Interaction):
        guild = interaction.guild
        member = interaction.user
        if not guild or not isinstance(member, discord.Member):
            return await interaction.response.send_message("Use this panel inside a server.", ephemeral=True)
        lock = self.creation_locks.setdefault((guild.id, member.id), asyncio.Lock())
        async with lock:
            return await self._create_personal_room_locked(interaction)

    async def _create_personal_room_locked(self, interaction: discord.Interaction):
        guild = interaction.guild
        member = interaction.user
        if not guild or not isinstance(member, discord.Member):
            return await interaction.response.send_message("Use this panel inside a server.", ephemeral=True)
        bot_member = guild.me
        if not bot_member or not bot_member.guild_permissions.manage_channels:
            return await interaction.response.send_message("Liebe needs **Manage Channels** permission to create and manage temporary rooms.", ephemeral=True)
        existing = await self.get_user_room(guild.id, member.id)
        if existing:
            if member.voice and member.voice.channel and member.voice.channel.id != existing.id and bot_member.guild_permissions.move_members:
                try:
                    await member.move_to(existing, reason="Returning owner to their existing temporary room")
                except discord.HTTPException:
                    pass
            return await interaction.response.send_message(f"You already have a temporary room: {existing.mention}. Use the panel controls while you're inside it.", ephemeral=True)
        if not member.voice or not member.voice.channel:
            return await interaction.response.send_message("Join any voice channel first, then press **Create My VC**. Liebe will create your private room and move you there when it has Move Members permission.", ephemeral=True)

        category = discord.utils.get(guild.categories, name=CATEGORY_NAME)
        try:
            if category is None:
                category = await guild.create_category(CATEGORY_NAME, reason="Liebe temporary voice room system")
            overwrites = {
                guild.default_role: discord.PermissionOverwrite(view_channel=False, connect=False),
                bot_member: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True, manage_channels=True, move_members=True),
                member: discord.PermissionOverwrite(view_channel=True, connect=True, speak=True),
            }
            channel = await guild.create_voice_channel(
                name=f"{member.display_name[:75]}'s room",
                category=category,
                overwrites=overwrites,
                reason=f"Personal temporary voice room for {member}",
            )
            async with aiosqlite.connect(DB_PATH) as db:
                await db.execute(
                    "INSERT INTO temp_voice_rooms (guild_id, channel_id, owner_id) VALUES (?, ?, ?)",
                    (guild.id, channel.id, member.id),
                )
                await db.commit()
        except aiosqlite.IntegrityError:
            existing = await self.get_user_room(guild.id, member.id)
            return await interaction.response.send_message(f"You already have a temporary room: {existing.mention if existing else 'Please try again.'}", ephemeral=True)
        except discord.Forbidden:
            return await interaction.response.send_message("I couldn't create the room. Check my Manage Channels permission and the category's permission overwrites.", ephemeral=True)
        except discord.HTTPException:
            log.exception("Temporary room creation failed in guild %s", guild.id)
            return await interaction.response.send_message("Discord couldn't create your room. Try again in a moment.", ephemeral=True)

        moved = False
        if member.voice and bot_member.guild_permissions.move_members:
            try:
                await member.move_to(channel, reason="Move owner into their new temporary voice room")
                moved = True
            except discord.HTTPException:
                pass
        note = "You have been moved into it." if moved else "Join it from the voice channel list. (Liebe needs Move Members permission to move you automatically.)"
        if not moved:
            asyncio.create_task(self.delete_if_still_empty(channel.id, 120))
        await interaction.response.send_message(f"Created your personal room: {channel.mention}\n{note}\nUse this panel to lock, hide, rename or delete it.", ephemeral=True)

    async def delete_if_still_empty(self, channel_id: int, delay: int):
        await asyncio.sleep(delay)
        channel = self.bot.get_channel(channel_id)
        if isinstance(channel, discord.VoiceChannel) and not any(not member.bot for member in channel.members) and await self.get_owner(channel_id) is not None:
            await self.delete_room(channel, "Temporary voice room was never joined")

    @commands.Cog.listener()
    async def on_ready(self):
        # First clear database rows for channels that no longer exist.
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT guild_id, channel_id FROM temp_voice_rooms") as cursor:
                rows = await cursor.fetchall()
        stale = []
        for guild_id, channel_id in rows:
            guild = self.bot.get_guild(int(guild_id))
            if guild is None or guild.get_channel(int(channel_id)) is None:
                stale.append((int(channel_id),))
        if stale:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.executemany("DELETE FROM temp_voice_rooms WHERE channel_id=?", stale)
                await db.commit()

        # Rebuild missing DB records from each room's explicit owner overwrite.
        # This recovers ownership if the host's SQLite file is reset.
        recovered = []
        for guild in self.bot.guilds:
            category = discord.utils.get(guild.categories, name=CATEGORY_NAME)
            if category is None:
                continue
            for channel in category.voice_channels:
                owner_id = None
                for target, overwrite in channel.overwrites.items():
                    if isinstance(target, discord.Role) or target.id == getattr(self.bot.user, "id", None):
                        continue
                    if overwrite.view_channel is True and overwrite.connect is True:
                        owner_id = target.id
                        break
                if owner_id is not None:
                    recovered.append((guild.id, channel.id, owner_id))
        if recovered:
            async with aiosqlite.connect(DB_PATH) as db:
                await db.executemany(
                    "INSERT OR IGNORE INTO temp_voice_rooms (guild_id, channel_id, owner_id) VALUES (?, ?, ?)",
                    recovered,
                )
                await db.commit()

        # Temporary rooms with no human members are stale, even if Liebe itself
        # is still connected to one for music playback.
        async with aiosqlite.connect(DB_PATH) as db:
            async with db.execute("SELECT guild_id, channel_id FROM temp_voice_rooms") as cursor:
                rows = await cursor.fetchall()
        empty_rooms = []
        for guild_id, channel_id in rows:
            guild = self.bot.get_guild(int(guild_id))
            channel = guild.get_channel(int(channel_id)) if guild else None
            if isinstance(channel, discord.VoiceChannel) and not any(not member.bot for member in channel.members):
                empty_rooms.append(channel)
        for channel in empty_rooms:
            await self.delete_room(channel, "Temporary voice room was empty after bot startup")

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState):
        channel = before.channel
        if not isinstance(channel, discord.VoiceChannel) or channel.id == getattr(after.channel, "id", None):
            return
        if await self.get_owner(channel.id) is None:
            return
        # Give Discord's voice-state cache a moment to update before checking
        # whether the channel has become empty.
        await asyncio.sleep(0.8)
        fresh = member.guild.get_channel(channel.id)
        if isinstance(fresh, discord.VoiceChannel) and not any(not room_member.bot for room_member in fresh.members):
            await self.delete_room(fresh, "Temporary voice room became empty")

    @app_commands.guild_only()
    @app_commands.command(name="voicepanel", description="Create and manage your own temporary voice room.")
    async def voice_panel(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="🔊 Liebe · My Voice Room",
            description=(
                "Create a personal temporary voice channel. While you're inside your room, use the controls to lock/unlock it, hide/show it, rename it, set a user limit or delete it.\n\n"
                "Rooms are deleted automatically when empty. Each member can own one room per server."
            ),
            color=discord.Color.blurple(),
        )
        await interaction.response.send_message(embed=embed, view=VoiceRoomPanel(self), ephemeral=True)


async def setup(bot: commands.Bot):
    cog = VoiceRoomsCog(bot)
    await cog.initialize()
    await bot.add_cog(cog)
