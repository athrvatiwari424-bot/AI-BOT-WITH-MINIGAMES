"""Safe, create-only server structure importer for Liebe.

Supports a source guild Liebe is in and official Discord template links. It never
removes or overwrites existing target-server content.
"""
import re
import logging
import io
import json
from datetime import datetime, timezone
from urllib.parse import urlparse
import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

DISCORD_TEMPLATE_RE = re.compile(r"(?:discord\.new/|discord(?:app)?\.com/templates?/)([A-Za-z0-9-]+)", re.I)
XENON_TEMPLATE_RE = re.compile(r"https?://(?:www\.)?xenon\.bot/templates/([A-Za-z0-9_-]+)", re.I)
logger = logging.getLogger(__name__)


def admin_only():
    async def predicate(interaction: discord.Interaction):
        return bool(interaction.guild and isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator)
    return app_commands.check(predicate)


class TemplateConfirmView(discord.ui.View):
    def __init__(self, cog, source_data, source_name):
        super().__init__(timeout=120)
        self.cog = cog
        self.source_data = source_data
        self.source_name = source_name
        self.processing = False

    @discord.ui.button(label="Create server structure", style=discord.ButtonStyle.success, emoji="📦")
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message("Only a server administrator can confirm this import.", ephemeral=True)
        if self.processing:
            return await interaction.response.send_message("This template import is already running.", ephemeral=True)
        self.processing = True
        for child in self.children:
            child.disabled = True
        await interaction.response.defer(ephemeral=True)
        try:
            await interaction.message.edit(view=self)
        except discord.HTTPException:
            pass
        try:
            result = await self.cog.apply_template(interaction.guild, self.source_data)
        except Exception:
            result = "The import stopped because of an unexpected error. Check the bot logs before trying again; some items may already have been created."
            logger.exception("Unexpected template import error in guild %s", interaction.guild.id)
        await interaction.followup.send(result, ephemeral=True)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        if self.processing:
            return await interaction.response.send_message("The import has already started and cannot be cancelled from this button.", ephemeral=True)
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content="Template import cancelled.", view=self, embed=None)


class TemplateSourceModal(discord.ui.Modal, title="Copy a server template"):
    source = discord.ui.TextInput(label="Server ID or Discord template URL", max_length=500, required=True)

    def __init__(self, cog):
        super().__init__()
        self.cog = cog

    async def on_submit(self, interaction: discord.Interaction):
        target = interaction.guild
        if not target or not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message("Only a server administrator can import a template.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            data, name = await self.cog.load_source_for_import(interaction, str(self.source.value))
        except (ValueError, aiohttp.ClientError, TimeoutError) as error:
            return await interaction.followup.send(f"Could not load template: {str(error)[:300]}", ephemeral=True)
        embed = discord.Embed(
            title="📦 Confirm Template Import",
            description=(f"**Source:** {name}\n**Roles:** {len(data.get('roles', []))}\n"
                         f"**Channels/categories:** {len(data.get('channels', []))}\n\n"
                         "This is additive and will not delete existing server content."),
            color=discord.Color.blurple(),
        )
        await interaction.followup.send(embed=embed, view=TemplateConfirmView(self.cog, data, name), ephemeral=True)


class ServerControlPanel(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=300)
        self.cog = cog

    async def interaction_check(self, interaction: discord.Interaction):
        if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            await interaction.response.send_message("Only server administrators can use this panel.", ephemeral=True)
            return False
        return True

    @discord.ui.button(label="Create Template", style=discord.ButtonStyle.primary, emoji="🔗", row=0)
    async def create_template(self, interaction: discord.Interaction, button: discord.ui.Button):
        guild = interaction.guild
        if not guild:
            return await interaction.response.send_message("Use this panel inside a server.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            templates = await guild.templates()
            if len(templates) >= 5:
                return await interaction.followup.send("This server has reached Discord's five-template limit. Remove an old template in Server Settings first.", ephemeral=True)
            template = await guild.create_template(name=f"{guild.name} · Liebe")
            await interaction.followup.send(f"**Template created**\n{template.url}", ephemeral=True)
        except discord.Forbidden:
            await interaction.followup.send("I need Manage Server permission to create templates.", ephemeral=True)
        except discord.HTTPException as error:
            await interaction.followup.send(f"Discord could not create the template: {str(error)[:200]}", ephemeral=True)

    @discord.ui.button(label="Copy Template", style=discord.ButtonStyle.success, emoji="📥", row=0)
    async def copy_template(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(TemplateSourceModal(self.cog))

    @discord.ui.button(label="Download Backup", style=discord.ButtonStyle.secondary, emoji="💾", row=1)
    async def download_backup(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not interaction.guild:
            return await interaction.response.send_message("Use this panel inside a server.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            backup = await self.cog.create_backup_file(interaction.guild)
            await interaction.followup.send("Your server structure backup is ready. Keep this file somewhere safe.", file=backup, ephemeral=True)
        except discord.HTTPException as error:
            await interaction.followup.send(f"Could not create the backup: {str(error)[:200]}", ephemeral=True)

    @discord.ui.button(label="Restore Instructions", style=discord.ButtonStyle.secondary, emoji="♻️", row=1)
    async def restore_instructions(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_message("Upload your Liebe JSON backup using `/backup-restore file:`. Liebe will show a confirmation preview before creating anything.", ephemeral=True)


class ServerTemplates(commands.Cog):
    def __init__(self, bot: commands.Bot):
        self.bot = bot

    async def _fetch_discord_template(self, url: str):
        parsed = urlparse(url)
        host = (parsed.hostname or "").lower()
        allowed = {"discord.new", "www.discord.new", "discord.com", "www.discord.com", "discordapp.com", "www.discordapp.com", "discordtemplates.me", "www.discordtemplates.me"}
        if host not in allowed:
            raise ValueError("For safety, I can only import official Discord template links or discordtemplates.me pages. Other template websites use incompatible formats.")
        match = DISCORD_TEMPLATE_RE.search(url)
        if not match and host.endswith("discordtemplates.me"):
            timeout = aiohttp.ClientTimeout(total=12)
            async with aiohttp.ClientSession(timeout=timeout) as session:
                async with session.get(url, allow_redirects=True) as response:
                    if response.status != 200:
                        raise ValueError("I could not open that template page.")
                    html = await response.text()
                    match = DISCORD_TEMPLATE_RE.search(html)
        if not match:
            raise ValueError("That page does not expose an official Discord template link. Paste a Discord template URL instead.")
        code = match.group(1)
        timeout = aiohttp.ClientTimeout(total=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(f"https://discord.com/api/v10/guilds/templates/{code}") as response:
                if response.status != 200:
                    raise ValueError(f"Discord template could not be loaded (HTTP {response.status}).")
                data = await response.json()
        source = data.get("serialized_source_guild") or {}
        if not source.get("channels"):
            raise ValueError("This Discord template does not contain a readable channel structure.")
        return source, data.get("name") or source.get("name") or "Discord template"

    def _guild_to_data(self, guild: discord.Guild):
        roles = []
        for role in sorted(guild.roles, key=lambda item: item.position):
            if role.is_default() or role.managed:
                continue
            roles.append({"id": role.id, "name": role.name, "permissions": role.permissions.value, "color": role.colour.value, "hoist": role.hoist, "mentionable": role.mentionable, "position": role.position})
        channels = []
        for channel in guild.channels:
            if isinstance(channel, discord.CategoryChannel):
                kind = 4
            elif isinstance(channel, discord.TextChannel):
                kind = 0
            elif isinstance(channel, discord.VoiceChannel):
                kind = 2
            else:
                continue
            overwrites = []
            for target, overwrite in channel.overwrites.items():
                if isinstance(target, discord.Role):
                    allow, deny = overwrite.pair()
                    overwrites.append({"id": target.id, "type": 0, "allow": allow.value, "deny": deny.value})
            channels.append({"id": channel.id, "name": channel.name, "type": kind, "parent_id": channel.category_id, "position": channel.position, "topic": getattr(channel, "topic", None), "nsfw": getattr(channel, "nsfw", False), "slowmode": getattr(channel, "slowmode_delay", 0), "bitrate": getattr(channel, "bitrate", None), "user_limit": getattr(channel, "user_limit", 0), "overwrites": overwrites})
        return {"guild_id": guild.id, "roles": roles, "channels": channels}

    async def apply_template(self, target: discord.Guild, data: dict) -> str:
        me = target.me
        if not me or not me.guild_permissions.manage_channels or not me.guild_permissions.manage_roles:
            return "I need Manage Channels and Manage Roles permissions in this server."
        roles = data.get("roles") or []
        channels = data.get("channels") or []
        if len(roles) > 50 or len(channels) > 100:
            return "This template is too large for one safe import (limit: 50 roles and 100 channels)."
        role_map = {}
        created_roles = 0
        skipped_roles = 0
        existing_roles = {role.name.casefold(): role for role in target.roles if not role.is_default() and not role.managed}
        # Reuse same-named roles instead of duplicating them on repeated imports.
        for role_data in sorted(roles, key=lambda r: int(r.get("position", 0))):
            name = str(role_data.get("name") or "Imported Role")[:100]
            existing_role = existing_roles.get(name.casefold())
            if existing_role is not None:
                role_map[int(role_data.get("id", 0))] = existing_role
                skipped_roles += 1
                continue
            permissions = discord.Permissions(int(role_data.get("permissions", 0)))
            # Imported templates are untrusted input. Never let a template grant
            # administrative, moderation, or server-structure control by default.
            restricted_permissions = (
                "administrator", "manage_guild", "manage_roles", "manage_channels",
                "manage_webhooks", "manage_messages", "manage_threads",
                "manage_expressions", "manage_emojis", "manage_emojis_and_stickers",
                "manage_events", "ban_members", "kick_members", "moderate_members",
                "mention_everyone", "manage_nicknames", "mute_members",
                "deafen_members", "move_members",
            )
            for permission_name in restricted_permissions:
                if hasattr(permissions, permission_name):
                    setattr(permissions, permission_name, False)
            try:
                role = await target.create_role(name=name, permissions=permissions, colour=discord.Colour(int(role_data.get("color", 0))), hoist=bool(role_data.get("hoist", False)), mentionable=bool(role_data.get("mentionable", False)), reason="Liebe template import")
                role_map[int(role_data.get("id", 0))] = role
                existing_roles[name.casefold()] = role
                created_roles += 1
            except discord.HTTPException:
                continue

        source_guild_id = int(data.get("guild_id") or data.get("id") or 0)

        def make_overwrites(raw):
            result = {target.default_role: discord.PermissionOverwrite()}
            for item in raw or []:
                if int(item.get("type", 0)) != 0:
                    continue
                source_id = int(item.get("id", 0))
                dest = target.default_role if source_id in (0, source_guild_id) else role_map.get(source_id)
                if dest is None:
                    continue
                allow = discord.Permissions(int(item.get("allow", 0)))
                deny = discord.Permissions(int(item.get("deny", 0)))
                # Channel overwrites are untrusted too; do not re-grant dangerous
                # moderation/management access through a role or @everyone rule.
                for permission_name in (
                    "administrator", "manage_guild", "manage_roles", "manage_channels",
                    "manage_webhooks", "manage_messages", "manage_threads",
                    "manage_expressions", "manage_emojis", "manage_emojis_and_stickers",
                    "manage_events", "ban_members", "kick_members", "moderate_members",
                    "mention_everyone", "manage_nicknames", "mute_members",
                    "deafen_members", "move_members",
                ):
                    if hasattr(allow, permission_name):
                        setattr(allow, permission_name, False)
                result[dest] = discord.PermissionOverwrite.from_pair(allow, deny)
            return result

        source_channels = channels
        categories = [c for c in source_channels if int(c.get("type", -1)) == 4]
        other_channels = [c for c in source_channels if int(c.get("type", -1)) in (0, 2, 5)]
        channel_map = {}
        created_channels = 0
        skipped_channels = 0
        existing_categories = {category.name.casefold(): category for category in target.categories}
        for item in sorted(categories, key=lambda c: int(c.get("position", 0))):
            category_name = str(item.get("name") or "Imported Category")[:100]
            existing_category = existing_categories.get(category_name.casefold())
            if existing_category is not None:
                channel_map[int(item.get("id", 0))] = existing_category
                skipped_channels += 1
                continue
            try:
                created = await target.create_category(category_name, overwrites=make_overwrites(item.get("permission_overwrites") or item.get("overwrites")), reason="Liebe template import")
                channel_map[int(item.get("id", 0))] = created
                existing_categories[category_name.casefold()] = created
                created_channels += 1
            except discord.HTTPException:
                continue
        for item in sorted(other_channels, key=lambda c: int(c.get("position", 0))):
            parent = channel_map.get(int(item.get("parent_id") or 0))
            name = str(item.get("name") or "imported-channel")[:100]
            overwrites = make_overwrites(item.get("permission_overwrites") or item.get("overwrites"))
            kind = int(item.get("type", 0))
            existing_match = next((channel for channel in target.channels
                                   if channel.name.casefold() == name.casefold()
                                   and channel.category_id == (parent.id if parent else None)
                                   and ((kind in (0, 5) and isinstance(channel, discord.TextChannel))
                                        or (kind == 2 and isinstance(channel, discord.VoiceChannel)))), None)
            if existing_match is not None:
                skipped_channels += 1
                continue
            try:
                if kind in (0, 5):
                    created = await target.create_text_channel(name, category=parent, topic=(item.get("topic") or None), nsfw=bool(item.get("nsfw", False)), slowmode_delay=min(int(item.get("rate_limit_per_user", item.get("slowmode", 0)) or 0), 21600), overwrites=overwrites, reason="Liebe template import")
                else:
                    bitrate = item.get("bitrate")
                    kwargs = {"category": parent, "overwrites": overwrites, "reason": "Liebe template import"}
                    if bitrate:
                        kwargs["bitrate"] = min(int(bitrate), target.bitrate_limit)
                    kwargs["user_limit"] = min(int(item.get("user_limit", 0) or 0), 99)
                    created = await target.create_voice_channel(name, **kwargs)
                channel_map[int(item.get("id", 0))] = created
                created_channels += 1
            except discord.HTTPException:
                continue
        return (f"✅ Template structure imported. Created **{created_roles} roles** and **{created_channels} channels/categories**. "
                f"Skipped **{skipped_roles} existing roles** and **{skipped_channels} existing channels/categories** to prevent duplicates. "
                "Existing items were not overwritten or deleted. Administrative and high-impact moderation permissions were stripped from imported roles.")

    async def load_source_for_import(self, interaction: discord.Interaction, source: str):
        target = interaction.guild
        source = source.strip()
        if source.isdigit():
            source_guild = self.bot.get_guild(int(source))
            if not source_guild:
                raise ValueError("Liebe is not in that source server, or the server ID is invalid.")
            source_member = source_guild.get_member(interaction.user.id)
            if source_member is None:
                try:
                    source_member = await source_guild.fetch_member(interaction.user.id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    source_member = None
            if not source_member or not source_member.guild_permissions.administrator:
                raise ValueError("You must also be an Administrator in the source server.")
            return self._guild_to_data(source_guild), source_guild.name
        if XENON_TEMPLATE_RE.fullmatch(source):
            raise ValueError("Xenon template pages do not expose a public third-party import format. Use a Discord template link or a source server where you are an Administrator.")
        return await self._fetch_discord_template(source)

    async def create_backup_file(self, guild: discord.Guild) -> discord.File:
        payload = {
            "format": "liebe-server-backup",
            "version": 1,
            "created_at": datetime.now(timezone.utc).isoformat(),
            "source_guild_name": guild.name,
            "source_guild_id": guild.id,
            **self._guild_to_data(guild),
        }
        raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
        return discord.File(io.BytesIO(raw), filename=f"liebe-backup-{guild.id}.json")

    @app_commands.guild_only()
    @app_commands.command(name="server-panel", description="Open Liebe's server templates and backup control panel")
    @app_commands.default_permissions(administrator=True)
    @admin_only()
    async def server_panel(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="🧩 Liebe · Server Control Center",
            description=(
                "Manage server templates and structure backups from one place.\n\n"
                "**Create template** · Generate an official Discord template link\n"
                "**Copy template** · Import a Discord template or another server where you are an Administrator\n"
                "**Create backup** · Download a JSON backup of roles, channels and category structure\n"
                "**Restore backup** · Upload a backup with `/backup-restore`\n\n"
                "Imports are additive: existing channels and roles are not deleted or overwritten."
            ),
            color=discord.Color.blurple(),
        )
        await interaction.response.send_message(embed=embed, view=ServerControlPanel(self), ephemeral=True)

    @app_commands.guild_only()
    @app_commands.command(name="backup-restore", description="Restore roles and channel structure from a Liebe JSON backup")
    @app_commands.describe(file="A JSON file created by Liebe's server backup panel")
    @app_commands.default_permissions(administrator=True)
    @admin_only()
    async def backup_restore(self, interaction: discord.Interaction, file: discord.Attachment):
        if file.size > 5_000_000:
            return await interaction.response.send_message("Backup file is too large (5 MB maximum).", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            payload = json.loads((await file.read()).decode("utf-8"))
            if payload.get("format") != "liebe-server-backup" or payload.get("version") != 1:
                raise ValueError("This is not a supported Liebe backup file.")
            if not isinstance(payload.get("roles"), list) or not isinstance(payload.get("channels"), list):
                raise ValueError("Backup is missing its roles or channels data.")
            if len(payload["roles"]) > 50 or len(payload["channels"]) > 100:
                raise ValueError("Backup exceeds the safe import limits of 50 roles and 100 channels.")
        except (UnicodeDecodeError, json.JSONDecodeError, ValueError) as error:
            return await interaction.followup.send(f"Could not read backup: {str(error)[:250]}", ephemeral=True)
        embed = discord.Embed(
            title="♻️ Confirm Backup Restore",
            description=(f"**Source:** {payload.get('source_guild_name', 'Unknown server')}\n"
                         f"**Roles:** {len(payload['roles'])}\n"
                         f"**Channels/categories:** {len(payload['channels'])}\n\n"
                         "This adds missing structure. Existing items will not be overwritten or deleted."),
            color=discord.Color.orange(),
        )
        await interaction.followup.send(embed=embed, view=TemplateConfirmView(self, payload, "Liebe backup"), ephemeral=True)

    @app_commands.guild_only()
    @app_commands.command(name="template-create", description="Create a shareable Discord template from this server")
    @app_commands.describe(name="Name shown on the Discord template page", description="Optional short description")
    @admin_only()
    async def template_create(
        self,
        interaction: discord.Interaction,
        name: app_commands.Range[str, 1, 100],
        description: app_commands.Range[str, 1, 120] | None = None,
    ):
        guild = interaction.guild
        if not guild:
            return await interaction.response.send_message("Use this command inside a server.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        try:
            existing = await guild.templates()
            if len(existing) >= 5:
                return await interaction.followup.send(
                    "This server has reached Discord's limit of five active templates. Delete an old template in Server Settings, then try again.",
                    ephemeral=True,
                )
            template = await guild.create_template(name=name, description=description)
            await interaction.followup.send(
                f"✅ Created a shareable template for **{guild.name}**.\n{template.url}\n\nShare this link with anyone who wants to start a server from this structure.",
                ephemeral=True,
            )
        except discord.Forbidden:
            await interaction.followup.send("I need Manage Server permission to create a Discord template.", ephemeral=True)
        except discord.HTTPException as error:
            await interaction.followup.send(f"Discord could not create the template: {str(error)[:250]}", ephemeral=True)

    @app_commands.guild_only()
    @app_commands.command(name="template-copy", description="Import a server structure from another Liebe server or Discord template link")
    @app_commands.default_permissions(administrator=True)
    @app_commands.describe(source="Source server ID or official Discord template URL")
    @admin_only()
    async def template_copy(self, interaction: discord.Interaction, source: app_commands.Range[str, 1, 500]):
        target = interaction.guild
        me = target.me
        if not me or not me.guild_permissions.manage_channels or not me.guild_permissions.manage_roles:
            return await interaction.response.send_message("I need Manage Channels and Manage Roles permissions in this server.", ephemeral=True)
        await interaction.response.defer(ephemeral=True)
        source_data = None
        source_name = ""
        if source.strip().isdigit():
            source_guild = self.bot.get_guild(int(source.strip()))
            if not source_guild:
                return await interaction.followup.send("I am not in that source server, or the server ID is invalid.", ephemeral=True)
            source_member = source_guild.get_member(interaction.user.id)
            if source_member is None:
                try:
                    source_member = await source_guild.fetch_member(interaction.user.id)
                except (discord.NotFound, discord.Forbidden, discord.HTTPException):
                    source_member = None
            if not source_member or not source_member.guild_permissions.administrator:
                return await interaction.followup.send(
                    "You must also be an Administrator in the source server before Liebe can copy its structure.",
                    ephemeral=True,
                )
            source_data = self._guild_to_data(source_guild)
            source_name = source_guild.name
        else:
            if XENON_TEMPLATE_RE.fullmatch(source.strip()):
                return await interaction.followup.send(
                    "I can read official Discord template links and source server IDs. "
                    "Xenon's public template pages do not expose a third-party import format; "
                    "its documented API is restricted to approved partners, so I cannot safely "
                    "load a Xenon template ID directly. Use a Discord template link or a source "
                    "server where you have Administrator permission.", ephemeral=True
                )
            try:
                source_data, source_name = await self._fetch_discord_template(source.strip())
            except (ValueError, aiohttp.ClientError, TimeoutError) as error:
                return await interaction.followup.send(f"Could not load template: {str(error)[:350]}", ephemeral=True)
        roles = len(source_data.get("roles", []))
        channels = len(source_data.get("channels", []))
        embed = discord.Embed(title="📦 Confirm Server Template Import", description=f"**Source:** {source_name}\n**Roles:** {roles}\n**Channels/categories:** {channels}\n\nThis adds new roles and channels to **{target.name}**. It will not delete or overwrite existing items. Imported roles will not receive Administrator permission.", color=discord.Color.blurple())
        await interaction.followup.send(embed=embed, view=TemplateConfirmView(self, source_data, source_name), ephemeral=True)


async def setup(bot: commands.Bot):
    await bot.add_cog(ServerTemplates(bot))
