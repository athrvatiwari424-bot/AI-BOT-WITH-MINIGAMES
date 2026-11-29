# Liebe Bot V1.04 · Deployment

## Render deployment

1. Extract this ZIP and replace the files in the bot's GitHub repository with these files.
2. Commit and push the updated repository to the branch connected to Render.
3. In Render, open the existing service and go to **Settings → Build → Source**.
4. Change the runtime to **Docker** and deploy. This is important: the Dockerfile pins Python 3.11 and installs FFmpeg/Opus. A native Render Python runtime may use a different Python version and will not automatically install the system FFmpeg binary. Render will build the included `Dockerfile`; do not override its Docker start command.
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

The bot needs the permissions relevant to the features you enable. For music, grant **View Channels**, **Connect**, and **Speak** in the target voice channels. For personal temporary voice rooms, grant **Manage Channels**; **Move Members** lets Liebe move the owner into the new room automatically. Other modules may need their own moderation, role, message, and channel permissions.

## Music usage

1. Join a voice channel.
2. Run `/playmusic` and enter a song title or supported source URL.
3. Autocomplete searches YouTube and SoundCloud. If providers are slow, select the always-available `Search all sources for...` option to open the regular result picker.
4. Choose a result. Liebe joins your voice channel and starts playback.
4. Use `/musicpanel` or `/panel` → Music for pause/resume, rewind 10 seconds, skip, stop, loop, queue, clear queue and volume (up to 100%). A supported YouTube playlist URL adds up to 50 tracks to the queue. Direct links are handled by yt-dlp-supported extractors where available; Spotify links are not a guaranteed playable source.

The bot will not move from another active voice channel. Music queues are held in memory and are cleared when the bot restarts. Provider availability and stream extraction can change, so no third-party source can be guaranteed to work for every track.

## Personal temporary voice rooms

1. Join any voice channel and run `/voicepanel` (or `/panel` → My Voice Room).
2. Press **Create My VC**. Liebe creates a private room for you and moves you there when it has Move Members permission.
3. Use the panel to lock/unlock, hide/show, rename, set the user limit, or delete your room.
4. Each member can own one room per server. Empty rooms are deleted automatically; rooms that cannot be auto-joined are cleaned up after two minutes if nobody joins.

## Important

- Never commit `.env`, bot tokens, or Gemini API keys.
- Python compilation passed during packaging. The logging Cog callback names were also checked for discord.py reserved prefixes (`bot_` / `cog_`), and the `/bot-log` and `/bot-update-log` slash command names are preserved. This environment had no network access, so I could not install the requirements or run a live Discord/voice test here. Verify the first Render deployment and test music in a private staging server before relying on it.
- SQLite files are stored in the service working directory. Check your Render storage configuration if you need data to survive service replacement or filesystem resets.


## YouTube music playback dependency (important)

Use the **Docker** runtime on Render so the included Dockerfile is used. It installs FFmpeg, Opus, and Deno. `requirements.txt` installs `yt-dlp[default]`, which includes the matching `yt-dlp-ejs` challenge scripts needed for current YouTube extraction. A native Python runtime that ignores this Dockerfile will not receive Deno from this setup.


Music search note: results are sourced from YouTube Music Songs and SoundCloud, and long/unknown-duration results are filtered (15-minute maximum). YouTube may still block server-side playback with an authentication/anti-bot challenge; use an available SoundCloud or other supported public source in that case.

## Music voice diagnostics
After deploying the music reliability hotfix, run `/music-test` while in a voice channel. It plays a short locally generated tone and does not use YouTube or SoundCloud.
- If the tone is audible, Discord voice/FFmpeg/Opus transport works; investigate the selected track's provider or stream URL.
- If the tone is silent, inspect Render logs for `Music: first PCM frame`, `audio source ended`, and `local voice test` entries. Check Connect/Speak permissions and server mute/deafen state.
The music player now forwards extractor HTTP headers to FFmpeg and logs whether non-silent PCM frames were actually produced.
