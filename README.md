# ZYKSU Checker Bot

Telegram bot for checking `@hi2.in` and `@telegmail.com` emails against Instagram,
with token economy, referrals, daily bonus, leaderboard, and admin panel.

## Deploy on Render

1. Fork / push this repo to GitHub.
2. Create a **secret Gist** at https://gist.github.com with filename `users_db.json` and content `{}`.
3. Create a GitHub **fine-grained PAT** with `Gists: Read and write` scope.
4. On Render: **New → Web Service** → connect this repo (auto-detects `render.yaml`).
5. Add these Environment Variables on Render:

   | Key | Value |
   |---|---|
   | `BOT_TOKEN` | Main bot token from @BotFather |
   | `ADMIN_BOT_TOKEN` | Admin notification bot token |
   | `ADMIN_CHAT_ID` | Your Telegram UID |
   | `GH_GIST_ID` | Gist ID from step 2 |
   | `GH_TOKEN` | GitHub PAT from step 3 |

6. Deploy.

## Uptime Monitoring

Render free tier sleeps after 15min. Point **UptimeRobot** HTTP monitor to
your Render URL with 5-min interval to keep it awake.

## Admin Commands

Run `/menu` as the configured admin to see all commands:
`/total_user`, `/leaderboard`, `/send_boardcast`, `/send_token_all_user`,
`/send_token`, `/ban_user`, `/unban_user`, `/admin_stats`.