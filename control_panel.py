"""Unified navigation panel for Liebe's existing system controls."""
import aiosqlite
import discord
from discord import app_commands
from discord.ext import commands


class AIChannelPanel(discord.ui.View):
    def __init__(self, cog):
        super().__init__(timeout=180)
        self.cog = cog
        picker = discord.ui.ChannelSelect(
            placeholder="Choose the AI chat channel",
            channel_types=[discord.ChannelType.text],
            min_values=1,
            max_values=1,
        )
        async def choose(interaction: discord.Interaction):
            if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
                return await interaction.response.send_message("Administrator permission is required.", ephemeral=True)
            channel = picker.values[0]
            if not self.cog.clients:
                return await interaction.response.send_message("Gemini API keys are not configured on the host.", ephemeral=True)
            self.cog.ai_channels[interaction.guild.id] = channel.id
            self.cog.channel_history[channel.id] = []
            async with aiosqlite.connect("bot_data.db") as db:
                await db.execute(
                    "INSERT INTO ai_chat_channels (guild_id, channel_id) VALUES (?, ?) "
                    "ON CONFLICT(guild_id) DO UPDATE SET channel_id=excluded.channel_id",
                    (interaction.guild.id, channel.id),
                )
                await db.commit()
            await interaction.response.send_message(
                f"AI chat channel is configured as {channel.mention}. Liebe only answers direct mentions and replies to its own messages. Ordinary member-to-member chat does not trigger AI.",
                ephemeral=True,
            )
        picker.callback = choose
        self.add_item(picker)

    @discord.ui.button(label="Disable AI channel", style=discord.ButtonStyle.danger, emoji="⏹️")
    async def disable_ai(self, interaction: discord.Interaction, button: discord.ui.Button):
        if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
            return await interaction.response.send_message("Administrator permission is required.", ephemeral=True)
        self.cog.ai_channels.pop(interaction.guild.id, None)
        async with aiosqlite.connect("bot_data.db") as db:
            await db.execute("DELETE FROM ai_chat_channels WHERE guild_id=?", (interaction.guild.id,))
            await db.commit()
        await interaction.response.send_message("The configured AI channel has been cleared. Direct mentions and replies to Liebe still work in any channel.", ephemeral=True)


class ControlCenterView(discord.ui.View):
    def __init__(self, bot):
        super().__init__(timeout=300)
        self.bot = bot
        select = discord.ui.Select(
            placeholder="Choose a Liebe system",
            min_values=1,
            max_values=1,
            options=[
                discord.SelectOption(label="Games & Profiles", value="games", emoji="🎮", description="More Games, multiplayer duels and player stats"),
                discord.SelectOption(label="Cricket", value="cricket", emoji="🏏", description="Create and manage hand-cricket matches"),
                discord.SelectOption(label="Tickets", value="tickets", emoji="🎫", description="Ticket panel setup and management"),
                discord.SelectOption(label="AI Chat", value="ai", emoji="🤖", description="Configure the preferred AI chat channel"),
                discord.SelectOption(label="Moderation", value="moderation", emoji="🛡️", description="Open management controls"),
                discord.SelectOption(label="Templates & Backups", value="templates", emoji="📦", description="Create, copy, back up and restore server structure"),
                discord.SelectOption(label="Music", value="music", emoji="🎵", description="Open the music controller"),
                discord.SelectOption(label="My Voice Room", value="voice_rooms", emoji="🔊", description="Create and manage your personal temporary VC"),
                discord.SelectOption(label="Logs", value="logs", emoji="📋", description="Configure message, moderation and bot logs"),
            ],
        )
        select.callback = self.select_system
        self.add_item(select)

    async def select_system(self, interaction: discord.Interaction):
        key = interaction.data.get("values", [""])[0]
        guild = interaction.guild
        if not guild:
            return await interaction.response.send_message("Use this panel inside a server.", ephemeral=True)

        if key == "games":
            from extended_games import MoreGamesView
            embed = discord.Embed(title="🎮 Liebe · Games", description="Open the game library, start solo games, or challenge a friend to a five-round Trivia Duel. Profiles, achievements and server stats are public.", color=discord.Color.blurple())
            return await interaction.response.edit_message(embed=embed, view=MoreGamesView(interaction.user))

        if key == "cricket":
            embed = discord.Embed(title="🏏 Liebe · Cricket", description="Create a lobby with `/create`, let friends join with `/join`, then use `/toss` and `/start`. Host a match in a channel where players can see the lobby.", color=discord.Color.dark_purple())
            embed.add_field(name="Match commands", value="`/create` · `/join` · `/addbots` · `/toss` · `/start", inline=False)
            return await interaction.response.edit_message(embed=embed, view=self)

        if key == "tickets":
            embed = discord.Embed(title="🎫 Liebe · Tickets", description="Create a persistent public ticket panel in a channel. Members then use its buttons to open private support tickets.", color=discord.Color.blurple())
            embed.add_field(name="Admin setup", value="`/ticket-setup channel:`", inline=False)
            embed.add_field(name="Panel management", value="`/ticket-edit` · `/ticket-category`", inline=False)
            embed.add_field(name="Ticket staff action", value="`/ticket-close` inside a ticket", inline=False)
            return await interaction.response.edit_message(embed=embed, view=self)

        if key == "ai":
            cog = self.bot.get_cog("AIChatCog")
            if not cog:
                return await interaction.response.send_message("AI Chat extension is not loaded.", ephemeral=True)
            current = cog.ai_channels.get(guild.id)
            channel = guild.get_channel(current) if current else None
            embed = discord.Embed(title="🤖 Liebe · AI Chat", description=f"Configured channel: {channel.mention if channel else 'Not configured'}\n\nLiebe responds only to direct mentions and replies to its own messages. Ordinary member-to-member chat never triggers AI.", color=discord.Color.blurple())
            if isinstance(interaction.user, discord.Member) and interaction.user.guild_permissions.administrator:
                return await interaction.response.edit_message(embed=embed, view=AIChannelPanel(cog))
            return await interaction.response.edit_message(embed=embed, view=self)

        if key == "moderation":
            from moderation import ManageView
            if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.manage_channels:
                return await interaction.response.send_message("Manage Channels permission is required for the management panel. Moderation actions also enforce their own specific permissions.", ephemeral=True)
            embed = discord.Embed(title="🛡️ Liebe · Moderation & Management", description="Open the channel-management controls. For member-specific actions, use `/punishment member:`. Emergency actions have separate confirmation and Administrator checks.", color=discord.Color.red())
            return await interaction.response.edit_message(embed=embed, view=ManageView())

        if key == "templates":
            cog = self.bot.get_cog("ServerTemplates")
            if not cog:
                return await interaction.response.send_message("Server templates extension is not loaded.", ephemeral=True)
            if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.administrator:
                return await interaction.response.send_message("Administrator permission is required for templates and backups.", ephemeral=True)
            from server_templates import ServerControlPanel
            embed = discord.Embed(title="📦 Liebe · Templates & Backups", description="Create an official Discord template, copy a Discord template or another server, download a JSON structure backup, or restore a backup after reviewing a preview. Existing content is never deleted by the importer.", color=discord.Color.blurple())
            return await interaction.response.edit_message(embed=embed, view=ServerControlPanel(cog))

        if key == "music":
            cog = self.bot.get_cog("MusicCog")
            if not cog:
                return await interaction.response.send_message("Music extension is not loaded.", ephemeral=True)
            from music import MusicPanelView
            return await interaction.response.edit_message(embed=cog.build_panel_embed(guild), view=MusicPanelView(cog, guild.id))

        if key == "voice_rooms":
            cog = self.bot.get_cog("VoiceRoomsCog")
            if not cog:
                return await interaction.response.send_message("Temporary voice room system is not loaded.", ephemeral=True)
            from voice_rooms import VoiceRoomPanel
            embed = discord.Embed(
                title="🔊 Liebe · My Voice Room",
                description=(
                    "Create your own temporary voice channel, then lock/unlock it, hide/show it, rename it, "
                    "set a user limit or delete it. Rooms are automatically deleted when empty. "
                    "Each member can own one room per server."
                ),
                color=discord.Color.blurple(),
            )
            return await interaction.response.edit_message(embed=embed, view=VoiceRoomPanel(cog))

        if key == "logs":
            embed = discord.Embed(title="📋 Liebe · Logs", description="Configure logging channels with the commands below. The bot needs View Channel, Send Messages and Embed Links in each destination.", color=discord.Color.blurple())
            embed.add_field(name="Message logs", value="`/message-log channel:`", inline=True)
            embed.add_field(name="Moderation logs", value="`/mod-log channel:`", inline=True)
            embed.add_field(name="Bot logs", value="`/bot-log channel:`", inline=True)
            embed.add_field(name="Update announcements", value="`/bot-update-log enabled:`", inline=False)
            return await interaction.response.edit_message(embed=embed, view=self)


class ControlPanelCog(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    @app_commands.guild_only()
    @app_commands.command(name="panel", description="Open Liebe's unified system control center")
    async def panel(self, interaction: discord.Interaction):
        embed = discord.Embed(
            title="Liebe · Control Center",
            description="One place to navigate Liebe's systems. Choose Games, Cricket, Tickets, AI, Moderation, Templates & Backups, Music, My Voice Room or Logs below. Sensitive actions still check the user's server permissions individually.",
            color=discord.Color.blurple(),
        )
        embed.set_footer(text="Liebe Bot V1.04")
        await interaction.response.send_message(embed=embed, view=ControlCenterView(self.bot), ephemeral=True)


async def setup(bot):
    await bot.add_cog(ControlPanelCog(bot))
