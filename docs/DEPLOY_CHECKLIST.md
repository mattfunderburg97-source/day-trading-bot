# Deploy checklist: tradebot v0.1 (paper, 24/7)

"Deploy" here means: the bot runs unattended around the clock on this PC, **paper only**, and
records real decisions on live market data. Real-money trading is not part of v0.1
(`LIVE_TRADING_ENABLED = False`); see "After the finish line".

Last updated: 2026-12-17.

## Done

### Setup and code
- [x] Alpaca paper keys work: `tradebot alpaca-check` connects to Alpaca PAPER; account ACTIVE, $100,000 equity, $200,000 buying power, crypto enabled, not blocked
- [x] `WEBHOOK_SECRET` set (32 random characters, never shown on screen)
- [x] Trend sleeves send orders to the Alpaca paper account (`TRADEBOT_TREND_BROKER`): `trend-crypto-alpaca`, `trend-stock-alpaca`
- [x] Latest code merged: PR #1 (trend bot as Setup D, 24/7 daemon, dashboard, Alpaca check) is in `main`
- [x] Windows fix: dashboard page read as UTF-8 (`21be1e0`)
- [x] Windows fix: replay preview, research reports, `.env` loading, heartbeat and supervisor log read/written as UTF-8 (the replay preview and `tradebot research` crashed before this)
- [x] Supervisor stops the daemon with it and logs daemon output and crash tracebacks to `daemon.log` (`d73339c`)
- [x] Old branches cleaned up; `claude/trend-bot` kept as tag `archive/trend-bot`
- [x] Test suite: 136 passed

### Running 24/7
- [x] Windows scheduled task **tradebot daemon**: starts at logon, runs `.venv\Scripts\pythonw.exe deploy\run_forever.py`, no time limit, keeps running on battery
- [x] Crash restart tested: killed the daemon, supervisor restarted it in 10 s
- [x] Clean stop tested: `Stop-ScheduledTask` leaves no process behind and frees port 8787
- [x] PC never sleeps on AC power (desktop, no lid)
- [x] `heartbeat.json` is written every loop

### Verified on the running bot
- [x] Dashboard at http://localhost:8787 with all 6 tabs (Overview, Markets, Accounts, Trades, Log, Controls)
- [x] Accounts tab: Alpaca paper panel connected, bot positions match Alpaca, market calendar matches Alpaca for the next 60 days
- [x] Controls: Pause takes effect on the next loop and blocks new trades; Resume clears it; Check Alpaca now runs
- [x] Security: wrong secret is refused (HTTP 401) on both the webhook and the dashboard controls; unknown commands are refused (HTTP 400)
- [x] Risk gate end to end: a webhook alert with the stop above the entry was BLOCKed and written to the journal
- [x] First real crypto scan (`tradebot scan crypto`): runs on live Coinbase data (all skips on this run, which is normal)
- [x] History replay stress test (2023-05 to 2026-12, real trend code): $10,000 → $16,421 vs buy-and-hold $15,903, 32 trades, no errors

## To do: needs you

- [ ] **Phone alerts (required).** Unattended means you need to hear about stops, kills, errors and a stalled bot.
      Install the ntfy app, pick a long random topic, put `NOTIFY_URL=https://ntfy.sh/<topic>` in `.env`
      (or a Discord webhook URL), then restart: `Stop-ScheduledTask -TaskName 'tradebot daemon'` and
      `Start-ScheduledTask -TaskName 'tradebot daemon'`. Check: `daemon.log` says `Alerts: on`.
- [ ] **Move the journal out of OneDrive (recommended).** `journal.db` (SQLite) sits in the OneDrive-synced
      project folder and is written every loop; sync can lock or conflict it. Stop the task, move `journal.db`
      to a non-synced folder (for example `C:\tradebot-data\journal.db`), set `TRADEBOT_JOURNAL` to that path
      in `.env`, start the task. Back it up by copying the file once a week.
- [ ] **Start before logon (optional).** Today the bot starts when you log in, so after a reboot it waits for
      you. To start at boot instead, change the task's trigger to "At startup" and "Run whether user is
      logged on or not" in Task Scheduler (asks for admin and your password).
- [ ] **Webull sandbox keys (optional).** Only for routing stock day trades (setups A–C) to the Webull
      sandbox; without them those trades use the local paper simulator.
- [ ] **TradingView alerts (optional).** Needs a public HTTPS tunnel to port 8787 (for example Cloudflare Tunnel).

---

## 🏁 FINISH LINE: READY TO DEPLOY

All boxes under "Done" are checked and **Phone alerts** is done. At that point the bot is deployed:
paper only, 24/7, with alerts.

---

## After the finish line: paper trading test on live market data

The goal is data: real decisions on real prices, with no money at risk.

1. **Trend sleeves (Setup D):** already running in the daemon. Crypto decides just after 00:05 UTC each day,
   SPY 10 minutes before the US close. Orders go to the Alpaca paper account.
2. **Day-trading setups A–C:** the daemon does not scan these. Run the paper autopilot alongside it:
   `tradebot run crypto --auto` and, in market hours, `tradebot run stocks <symbols> --auto`.
3. **Review weekly:** `tradebot journal stats` (win rate, average win/loss in R, expectancy per setup),
   `tradebot journal events`, and the dashboard's Trades and Log tabs. Log your own manual trades with
   `tradebot journal add`.
4. **Exit criteria (rulebook):** 20+ paper entries per setup before judging a setup; Setup D needs months
   of forward data because it trades rarely (about 32 trades in 3.5 years of replay).

Real-money trading stays off in v0.1. Turning it on would be a separate code change and your decision,
only after the rulebook's stage gates are met on this paper data.
