# Liebe Bot V1.04 · Deployment

## Render deployment

1. Extract this ZIP and replace the files in the bot's GitHub repository with these files.
2. Commit and push the updated repository to the branch connected to Render.
3. In Render, open the existing service and go to **Settings → Build → Source**.
4. Change the runtime to **Docker** and deploy. Render will build the included `Dockerfile`; do not override its Docker start command.
5. In **Environment**, make sure these variables are set:
   - `DISCORD_TOKEN`
   - `GEMINI_API_KEY`
   - `GEMINI_API_KEY_2` (optional)
   - `GEMINI_API_KEY_3` (optional)
6. Trigger a deploy and inspect the logs. Startup now stops if a configured extension fails to load, so fix any missing dependency/configuration instead of treating a partial start as healthy.

## Discord Developer Portal

Enable the privileged intents used by the bot:

- Message Content Intent
- Server Members Intent

The bot needs the permissions relevant to the features you enable. For music, grant **View Channels**, **Connect**, and **Speak** in the target voice channels. Other modules may need their own moderation, role, message, and channel permissions.

## Music usage

1. Join a voice channel.
2. Run `/playmusic` and enter a song title or supported video URL.
3. Choose one of the search results. Liebe joins your voice channel and starts playback.
4. Use `/musicpanel` or `/panel` → Music for pause/resume, skip, stop, loop, volume, and queue controls.

The bot will not move from another active voice channel. Music queues are held in memory and are cleared when the bot restarts. Provider availability and stream extraction can change, so no third-party source can be guaranteed to work for every track.

## Important

- Never commit `.env`, bot tokens, or Gemini API keys.
- Python compilation passed during packaging. This environment had no network access, so I could not install the requirements or run a live Discord/voice test here. Verify the first Render deployment and test music in a private staging server before relying on it.
- SQLite files are stored in the service working directory. Check your Render storage configuration if you need data to survive service replacement or filesystem resets.
