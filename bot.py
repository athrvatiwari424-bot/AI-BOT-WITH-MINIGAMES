import os
import asyncio
import logging
from aiohttp import web
import discord
from discord.ext import commands
from discord import app_commands
from database import init_db

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("bot")

intents = discord.Intents.default()
intents.message_content = True
intents.members = True
bot = commands.Bot(command_prefix="!", intents=intents)
_commands_synced = False


@bot.tree.error
async def on_app_command_error(
    interaction: discord.Interaction,
    error: app_commands.AppCommandError,
):
    """Return a visible, safe error instead of leaving users with a failed interaction."""
    original = getattr(error, "original", error)
    logger.error(
        "Application command failed: command=%s user=%s guild=%s error=%r",
        getattr(interaction.command, "qualified_name", "unknown"),
        interaction.user.id,
        interaction.guild_id,
        original,
        exc_info=(type(original), original, original.__traceback__),
    )

    if isinstance(error, app_commands.MissingPermissions):
        missing = ", ".join(permission.replace("_", " ").title() for permission in error.missing_permissions)
        message = f"You need these Discord permissions: **{missing}**."
    elif isinstance(error, app_commands.CommandOnCooldown):
        message = f"Please wait **{error.retry_after:.1f}s** before trying again."
    elif isinstance(error, app_commands.NoPrivateMessage):
        message = "This command can only be used inside a server."
    elif isinstance(error, app_commands.CheckFailure):
        message = "You do not have permission to use this command, or this command is unavailable in this context."
    else:
        message = "Liebe hit an unexpected error while running that command. The error has been logged."

    try:
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    except discord.HTTPException:
        logger.exception("Could not send application-command error response")


@bot.event
async def on_ready():
    global _commands_synced
    await init_db()
    logger.info("Logged in as %s (ID: %s)", bot.user, bot.user.id)
    if not _commands_synced:
        try:
            synced = await bot.tree.sync()
            _commands_synced = True
            logger.info("Synced %s slash command(s).", len(synced))
            logger.info("Registered slash commands: %s", ", ".join(sorted(command.name for command in bot.tree.get_commands())))
        except Exception:
            logger.exception("Failed to sync slash commands")


async def load_extensions():
    initial_extensions = [
        "minigames",
        "extended_games",
        "moderation",
        "moderation_extras",
        "cricket",
        "music",
        "voice_rooms",
        "ai_chat",
        "conversational_moderation",
        "conversational_moderation_help",
        "community_features",
        "logging_system",
        "tickets",
        "server_templates",
        "control_panel",
    ]
    for extension in initial_extensions:
        try:
            await bot.load_extension(extension)
            logger.info("Loaded extension: %s", extension)
        except Exception:
            logger.exception("Failed to load extension %s", extension)
            # Every listed extension is part of this release. Fail fast rather
            # than reporting a healthy bot with silently missing features.
            raise


async def handle_ping(request):
    return web.Response(text="Bot is active and running!")


async def start_web_server():
    app = web.Application()
    app.router.add_get("/", handle_ping)
    runner = web.AppRunner(app)
    await runner.setup()
    port = int(os.environ.get("PORT", 10000))
    site = web.TCPSite(runner, "0.0.0.0", port)
    try:
        await site.start()
        logger.info("Health check web server running on port %s", port)
    except OSError as error:
        if error.errno == 98:
            logger.warning("Port %s is already in use, skipping web server bind.", port)
        else:
            raise


async def main():
    async with bot:
        await load_extensions()
        await start_web_server()
        token = os.getenv("DISCORD_TOKEN")
        if not token:
            logger.error("DISCORD_TOKEN environment variable is missing!")
            return
        await bot.start(token)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("Bot stopped manually.")
