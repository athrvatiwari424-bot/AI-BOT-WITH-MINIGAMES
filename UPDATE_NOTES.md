# Liebe Bot - Beta v1.032

This update is based on the latest expanded-games v1.03 project.

## Echo
- `/echo` now offers two output formats: normal bot-authored message or embed.
- The embed no longer says who invoked the command.
- Natural text `echo <message>` sends a normal message.
- Echo command usage is recorded in the mod log and, when configured, the separate bot log.

## AI chat
- Mentioning Liebe triggers AI chat in any guild text channel; `/setaichat` is no longer required for mention-triggered replies.
- A bare mention now receives a short prompt asking what the member needs.
- The configured AI channel still works as before.
- Existing three Gemini environment keys and model configuration are unchanged.

## Logging
- `/message-log <channel>` configures deleted and edited message logs.
- `/mod-log <channel>` configures command usage and command error logs.
- `/bot-log <channel>` configures bot-specific logs, including echo usage.
- `/bot-update-log [enabled]` must be run inside the configured mod-log channel. It enables/disables automatic version announcements there.
- Game commands are excluded from mod-log command activity.
- Logs use embeds with Discord timestamps and date/time footers.
- Cached message text, attachments, photo/file URLs, embed links and available forwarded-message snapshots are included.

## Tickets
- New `tickets.py` extension.
- `/ticket-setup <channel>` creates a panel and default Support, Sponsorship, General Help and Other categories.
- Buttons create private ticket channels under the matching category.
- `/ticket-edit <title> <description>` edits the panel embed.
- `/ticket-category <type> <category>` maps a ticket type to an existing category.
- Ticket owners and staff with Manage Channels/Administrator access can close tickets. Closing restricts the owner from sending and renames the channel; it does not delete it.
- Ticket panels and open tickets are persistent across restarts.

## Server templates
- New `server_templates.py` extension.
- `/template-create <name> [description]` creates a native, shareable Discord server template and returns its link (Discord limit: five active templates per server).
- `/template-copy <source>` accepts a source server ID (Liebe must be in that server) or an official Discord template URL. `discordtemplates.me` pages are supported when they expose an official Discord template link.
- Import requires administrator permission and confirmation.
- The importer is create-only: it does not delete or overwrite existing target roles/channels.
- It imports role names/colors/selected permissions and category/text/announcement/voice channel structure with role-based channel overwrites where available.
- Administrator and other high-impact administration/moderation permissions are stripped from imported roles by default.
- Copying from another Liebe server now also requires the command user to be an Administrator in that source server.
- Arbitrary website formats, message history, integrations, webhooks, emoji, member assignments, forum/stage channels and all other server data are not universally importable.

## Important logging limitations
- Discord does not provide the contents of a deleted message after the fact. Liebe caches messages while online; deleted messages sent before startup or not cached can only be logged as deletion events without their content.
- Attachment URLs and forwarded snapshots are logged only when Discord includes them in cached/raw message data. Some forwarded-message details are not exposed by Discord.
- Update announcements are opt-in per server and are posted once when `BOT_VERSION` changes in `logging_system.py`.
- There is no separate global "community enabled" switch in this project; configuring the log commands is the opt-in.

## Deployment
- No new third-party dependencies were added.
- `bot.py` now loads `logging_system`, `tickets`, and `server_templates`.
- Keep the existing `DISCORD_TOKEN` and Gemini API environment variables private; no key changes are required.


## Visibility and safety fixes (v1.032)
- `/games` and `/moregames` menus are public and can be used by any member; each game session belongs to the member who starts it.
- Member help now lists the game commands.
- `/profile`, `/achievements`, and `/serverstats` now post publicly so all server members can view the results.
- Private validation/error replies and private game interaction feedback remain ephemeral.
- Template imports strip high-impact permissions from roles and channel overwrites, require source-server Administrator access for source-server copies, prevent rapid double-click imports, and skip same-named existing roles/channels/categories to avoid duplicates.
- `/template-create` creates a shareable native Discord template. Slash-command sync now runs once per process instead of on every reconnect. Xenon template links are recognized and receive an explicit compatibility explanation rather than a misleading generic URL error; Xenon's documented public API is restricted to approved partners.

# Liebe Bot V1.04

## AI chat and latency
- AI responds only when a member directly mentions Liebe or replies to one of Liebe’s messages. It does not auto-reply to ordinary channel messages or continue a timed conversation window.
- Gemini now prefers `gemini-3.1-flash-lite`, rotates across configured API keys, and caps a turn at three bounded attempts with an 8-second request timeout per attempt instead of trying every model on every key sequentially.
- This is a bounded fallback strategy, not a guarantee of a specific response time; provider load, rate limits and network latency still matter.

## More Games multiplayer
- Added an actual two-player, five-round Trivia Duel flow to the public More Games menu.
- A member can challenge a friend, the invited friend must accept, and both players submit one answer per round.
- Scores are shared and win/loss/draw results are written to the existing minigame statistics.
- Other complex More Games titles remain solo editions; they have not been falsely relabeled as multiplayer.

## Server templates and backups panel
- Added `/server-panel`, an administrator-only panel with Create Template, Copy Template and Download Backup actions.
- Copy Template accepts an official Discord template URL or a source server ID where Liebe is installed and the user is an Administrator.
- Download Backup exports a JSON file containing the supported server structure: roles, categories, text/announcement/voice channels and role-based channel overwrites.
- Added `/backup-restore file:`. It validates the Liebe backup format, shows a confirmation preview, and restores additively using the same safe importer.
- Existing items are skipped rather than overwritten or deleted. High-impact administration/moderation permissions are stripped during import.
- This is a structure backup, not a full Discord backup: it does not contain message history, members, integrations, webhooks, emojis, attachments or every Discord channel type.

## Validation status
- All Python files pass `py_compile`.
- Live Discord interactions, Gemini API calls, permission behavior and actual server restore operations still require testing in a staging Discord server with the project's dependencies and credentials. Do not treat compile checks as a live integration test.

## Unified control center
- Added `/panel` as a single navigation entry point for Games, Cricket, Tickets, AI Chat, Moderation, Templates & Backups, Music and Logs.
- The panel opens the existing functional game, music, moderation and template controls where available; AI channel selection/disable is available directly in the panel.
- Cricket and ticket setup/log configuration pages currently provide their existing command workflows rather than replacing every setup command with a full interactive wizard. Existing commands remain available for compatibility.

## V1.04 release hardening
- AI trigger behavior is now strict opt-in: direct mentions or replies to Liebe only. The timed follow-up window was removed to avoid interrupting member-to-member conversations.
- `/playmusic` now searches for up to five results and lets the requester choose a track before playback. Liebe joins the requester's current voice channel automatically.
- Music refuses to move Liebe away from another active voice channel. Queue size is capped, playback errors are logged, and panel controls are limited to listeners in Liebe's voice channel.
- `requirements.txt` installs `discord.py[voice]`, which includes the Discord voice dependencies. `Dockerfile` installs FFmpeg and the Opus runtime library.
- Destructive `/nuke` and conversational `nuke` now require Administrator permission, including confirmation-button rechecks.
- The duplicate legacy `conversational_server_actions` listener remains unloaded because `conversational_moderation` already handles those text triggers; loading both would execute the same request twice.
- Startup now fails if any configured core extension fails to load instead of silently running a partial bot.

## Deployment note
- For Render, switch the existing service runtime to Docker and deploy the included `Dockerfile`; this installs FFmpeg, Opus, and the Linux voice build dependencies in a predictable image. Keep the start command defined by the Dockerfile. Render documents that a service runtime can be changed in Settings → Build → Source. Native Render runtimes currently include FFmpeg, but Docker is the more deterministic setup for the complete voice dependency stack.
- Required Discord bot permissions for music: View Channels, Connect, Speak. The bot must also have the server/channel permissions required by the other enabled features. Keep `DISCORD_TOKEN` and Gemini API keys in host environment variables, never in source files.
- Queues are in memory and are cleared on process restart. Music source availability can change, and not every URL/provider is guaranteed to play.
- Static validation: Python compilation passed in the build workspace. Runtime imports, Discord voice connection, FFmpeg playback, API calls and permission behavior still need a live staging-server test with the actual host environment.


## Music and personal voice rooms (V1.04 release update)

- `/playmusic` still searches songs and displays up to five selectable results. It now also recognizes YouTube playlist URLs and queues up to 50 playlist entries per request (subject to the 100-track queue cap). Playlist access depends on the playlist being public or accessible by its shared link.
- `/musicpanel` is public so listeners in Liebe's current voice channel can use the controls. It includes pause/resume, rewind 10 seconds, skip, stop, loop, queue view, clear queue, volume down/up and a Max Volume button capped at 100%.
- Rewind re-resolves the selected source and asks FFmpeg to seek. Seek support can vary by source; a stream that does not support seeking may fail to rewind.
- Added `/voicepanel` and a **My Voice Room** entry in `/panel`. Each member can create one private temporary voice channel per server, lock/unlock it, hide/show it, rename it, set a 0–99 user limit, or delete it.
- Temporary room ownership is stored in SQLite and survives bot restarts. Rooms are removed when empty. If Liebe cannot move the owner automatically, the owner can join the room manually; an unjoined empty room is cleaned up after two minutes.
- The temporary room starts private to its owner and server Administrators. Unlocking makes it visible/joinable by members according to server permissions.
- Temporary room setup requires **Manage Channels**. **Move Members** is additionally required for automatic movement into the newly created room.

## Validation status for this update

- All project Python files pass `py_compile` after extraction.
- Static checks confirm the new `voice_rooms` extension is loaded and the new slash commands are declared.
- This workspace does not have `discord.py`, `aiosqlite`, or `yt-dlp` installed and cannot perform live Discord voice/API tests. Test the music source, playlist extraction, rewind, and temporary room permission behavior in a staging server after deployment.


## Community hub move

- The official Liebe support/community server is now the central home for testers, friends, existing members and new community members: https://discord.gg/q49NCGCmYJ
- The private testing server is no longer intended to be the main community hub. Future updates, support, troubleshooting, bug reports, feature suggestions and community discussion should be centralised in the support server.
- A ready-to-post announcement is included as `ANNOUNCEMENT.md`.


## Log startup hotfix
- Renamed the internal callbacks behind `/bot-log` and `/bot-update-log`. The slash-command names remain unchanged, but the Python method names no longer begin with the reserved `bot_` prefix that prevents discord.py Cog loading.
- Updated the automatic release announcement version label so servers can receive the corrected release notice.


## Native music autocomplete update
- `/playmusic` now provides live Discord slash-command autocomplete suggestions while the user types a song query.
- Suggestions are searched from YouTube through yt-dlp and show up to ten matching tracks with durations.
- Selecting an autocomplete result and submitting the command queues that exact selected track and starts playback automatically; it does not show a second result picker.
- Manually typed search text still opens the interactive result selector, and supported YouTube playlist URLs still use playlist queue handling.
- Autocomplete searches are time-bounded to avoid hanging Discord's short autocomplete response window; if the source is slow or unavailable, suggestions may temporarily be empty.


## Music search reliability hotfix
- Native autocomplete now searches YouTube and SoundCloud in parallel using flat metadata extraction instead of resolving every audio stream while the user is typing.
- Added a persistent fallback autocomplete option (`Search all sources for...`) so a slow or blocked provider does not leave Discord showing zero choices. Selecting it opens the normal result picker.
- Autocomplete uses short server-side tokens instead of truncating source URLs to Discord's 100-character choice-value limit.
- Direct URLs are passed to yt-dlp's supported extractors rather than being restricted to YouTube links; actual availability still depends on the source and its access rules.
- Provider failures are isolated and logged, so one source failing does not suppress results from the other.


### Music playback repair
- Added Deno to the Docker image for YouTube's current JavaScript challenge handling.
- Upgraded yt-dlp dependency to the current supported release line and installed its default extras, including yt-dlp-ejs.
- Improved media URL selection when yt-dlp returns formats without a top-level URL.
- Added diagnostic logging when no audio-capable stream is returned.


## Message logging and music diagnostics hotfix

- Message-log is now delete-only to prevent edit events from flooding the configured log channel.
- Bot-authored messages are excluded from the message cache and deleted-message log.
- Deleted-message entries are compact: author, channel mention/link, deleted text, sent time, and attachment links.
- Duplicate delete events are suppressed in memory.
- Music command, voice connection, track resolution, FFmpeg startup, and audio-thread failures now emit explicit Render log entries.
- Music panel now displays voice connection state and an audio-resolving state.
- Playback errors are retained in the panel for diagnosis.

Live playback still requires a deployment test on the actual Render service and Discord voice channel.


## Song Search Repair
- Search uses YouTube Music Songs results instead of broad YouTube video search, plus SoundCloud fallback.
- Search and playlist entries longer than 15 minutes (or with unknown duration) are filtered out to avoid movies, compilations and long videos.
- YouTube sign-in/anti-bot failures now show a clear explanation and suggest another supported source; the bot does not attempt to bypass YouTube authentication.

## Music reliability hotfix (2026-11-29)
- Added forwarding of extractor-provided HTTP headers to FFmpeg so signed media streams that require User-Agent/Referer headers can be read.
- Added PCM frame diagnostics to Render logs, including first-frame and non-silent-frame counts.
- Added `/music-test`, a short locally generated tone that isolates Discord voice transport from remote music providers.
- Search now keeps flat search results whose duration metadata is omitted; the selected result is still fully resolved and rejected if longer than 15 minutes.
- Improved autocomplete failure logging so the exception type and representation are visible.


## External server response handling

`/ask` now detects when Liebe is being used as a user-installed app in a server where the bot is not a guild member. In that case it automatically defers and responds ephemerally, so it remains usable when the server disables public Use External Apps responses. In servers where Liebe is installed, `/ask` remains public by default; setting `private=True` always makes the response private.


## Roast-style AI and Echo mention fix
- AI chat and `/ask` now handle requests for playful roasts with harmless, non-sensitive humour. Sexual orientation and other sensitive traits are not used as insults or punchlines.
- `/echo` now allows explicit user mentions to notify the mentioned member. Role mentions, `@everyone`, and `@here` remain disabled to prevent mass pings.
