# Liebe V1.04 - Public /ask update

## Changes
- `/ask` replies are now public by default.
- `/ask private:true` makes the response visible only to the person who invoked it.
- The same visibility choice applies to cooldown notices, missing-key notices, and temporary Gemini error replies.
- Existing mention suppression and allowed-mentions protection are preserved.

## Deploy
Replace the existing project files with this ZIP's contents and redeploy. Discord will receive the updated `/ask` option after the bot syncs its application commands. If Discord still shows the old command schema, allow the bot's startup sync to complete and refresh/reopen the command picker.

## Verification
All project Python files passed `py_compile`. A live Discord/Gemini request was not run in this environment.


## External server response handling

`/ask` now detects when Liebe is being used as a user-installed app in a server where the bot is not a guild member. In that case it automatically defers and responds ephemerally, so it remains usable when the server disables public Use External Apps responses. In servers where Liebe is installed, `/ask` remains public by default; setting `private=True` always makes the response private.
