# tradebot online dashboard (Netlify)

Your PC runs `tradebot cloud-sync` (started by run_forever when CLOUD_URL is set). Every 20 s in
market hours (2 min otherwise) it sends the dashboard's data to this site, and it picks up any
button presses waiting here. Nothing on Netlify can reach your PC or your keys.

- Login: the password is CLOUD_VIEW_PASSWORD in the bot's .env (`tradebot cloud-password` copies it
  to the clipboard). Change it there and restart the bot; old logins stop working.
- Buttons: the browser signs each command with your webhook secret (HMAC, done in the browser); the
  secret itself never leaves your phone. The PC checks the signature, then runs the command.
- Pushes: the PC sends CLOUD_PUSH_TOKEN; this site only stores its SHA-256 (shared/push_hash.mjs).

Set up or re-key: `tradebot cloud-setup --url https://tradebot-dash.netlify.app`, then deploy this
folder: `cd cloud` and run the Netlify deploy command from here.
