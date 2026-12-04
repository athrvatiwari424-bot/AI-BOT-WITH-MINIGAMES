# Liebe V1.04 - Hybrid User Install Update

This update adds supported Discord user-install command contexts while preserving guild-installed bot functionality.

## Commands that can work without inviting Liebe to each server

- `/ask` - asks Liebe AI and returns a public response where allowed, and automatically uses a private response in servers where Liebe is not installed.
- `/echo` - posts a message or embed as Liebe in the current context. In a server, the invoking user must have **Manage Messages** or **Administrator**.
- `/poll` - creates a native Discord yes/no poll in the current context. Discord must allow the app to send polls in that channel.

These commands use Discord interaction responses. They do not attempt to use the bot account to read or send ordinary guild messages.

## Commands that still need Liebe installed in the server

Moderation, server configuration, reaction roles, invite tracking, welcome messages, channel management, music/voice, logging, tickets, and other guild resource operations still require a guild-installed bot with the relevant Discord permissions. User-install support is not a permission bypass.

## Required Discord Developer Portal settings

1. Open the Liebe application in the Discord Developer Portal.
2. Open **Installation**.
3. Enable **User Install** as an installation context. Keep **Guild Install** enabled too if you still want normal server bot installation.
4. For User Install, enable the `applications.commands` scope.
5. Keep the Guild Install scopes as `bot` and `applications.commands` for full server features.
6. Save the settings. Check the app's installation link includes the User Install option.
7. Restart/redeploy Liebe so the global command sync runs. Global command changes can take a little time to appear.

The exact labels in the Developer Portal may change as Discord updates its UI.

## Deployment

Replace the project files with the contents of this ZIP and push the complete project to the same GitHub repository/branch used by the host. Keep existing environment variables such as `DISCORD_TOKEN` and `GEMINI_API_KEY` configured in the hosting dashboard; do not put secrets in source files.

The update changes:
- `ai_chat.py` - adds `/ask` for user and guild installations.
- `community_features.py` - makes `/echo` and `/poll` available in user-install contexts; `/poll` now creates a native Discord poll.
- `bot.py` - adds a global application-command error handler so command exceptions receive a visible response instead of silently timing out.

## Important

A command showing up in Discord does not mean every command can run without the bot being in the server. Only the three commands listed above are designed for user-install use in this update. The rest continue to use guild resources and bot permissions.


## External server response handling

`/ask` now detects when Liebe is being used as a user-installed app in a server where the bot is not a guild member. In that case it automatically defers and responds ephemerally, so it remains usable when the server disables public Use External Apps responses. In servers where Liebe is installed, `/ask` remains public by default; setting `private=True` always makes the response private.
