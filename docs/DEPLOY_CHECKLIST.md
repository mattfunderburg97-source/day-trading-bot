# Deploy checklist: tradebot v0.1 (paper, 24/7)

"Deploy" here means: the bot runs unattended around the clock on this PC, **paper only**, and
records real decisions on live market data. Real-money trading is not part of v0.1
(`LIVE_TRADING_ENABLED = False`); see "After the finish line".

Last updated: 2026-12-19.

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
- [x] Test suite: 139 passed
- [x] Stock bars fall back to Alpaca's free IEX bars (regular hours only) when Yahoo refuses requests
- [x] Fix: trade cards crashed processes writing to a log file on Windows (cp1252); children now write UTF-8
- [x] Fix: Discord alerts were refused (HTTP 403, Python's default User-Agent); the notifier now sends its own

### Running 24/7
- [x] Windows scheduled task **tradebot daemon**: starts at logon, runs `.venv\Scripts\pythonw.exe deploy\run_forever.py`, no time limit, keeps running on battery
- [x] Crash restart tested: killed the daemon, supervisor restarted it in 10 s
- [x] Clean stop tested: `Stop-ScheduledTask` leaves no process behind and frees port 8787
- [x] PC never sleeps on AC power (desktop, no lid)
- [x] `heartbeat.json` is written every loop
- [x] Supervisor also runs the paper autopilots from `TRADEBOT_AUTOPILOTS` (crypto, and stocks SPY QQQ AAPL NVDA TSLA), each restarted on its own (tested), all stopped by `Stop-ScheduledTask` (tested); logs `autopilot-crypto.log`, `autopilot-stocks.log`
- [x] **Phone alerts on:** `NOTIFY_URL` is a Discord webhook (#tradebot server); a test alert arrived on the phone and `daemon.log` says `Alerts: on`

### Verified on the running bot
- [x] Dashboard at http://localhost:8787 with all 6 tabs (Overview, Markets, Accounts, Trades, Log, Controls)
- [x] Accounts tab: Alpaca paper panel connected, bot positions match Alpaca, market calendar matches Alpaca for the next 60 days
- [x] Controls: Pause takes effect on the next loop and blocks new trades; Resume clears it; Check Alpaca now runs
- [x] Security: wrong secret is refused (HTTP 401) on both the webhook and the dashboard controls; unknown commands are refused (HTTP 400)
- [x] Risk gate end to end: a webhook alert with the stop above the entry was BLOCKed and written to the journal
- [x] First real crypto scan (`tradebot scan crypto`): runs on live Coinbase data (all skips on this run, which is normal)
- [x] History replay stress test (2023-05 to 2026-12, real trend code): $10,000 → $16,421 vs buy-and-hold $15,903, 32 trades, no errors

### Explore mode (2026-12-19): get paper trades on the board
- [x] `TRADEBOT_RISK_PROFILE=explore`: looser PAPER gates (up to 10 positions at 10% each, 40 trades/day,
      any crypto pair or stock price, fee check only needs the target to beat fees, tight stops widened,
      trailing stop). `strict` puts the rulebook v0.1 limits back.
- [x] Strategy library E–I (EMA cross, RSI reversion, Bollinger bounce, MACD cross, Donchian breakout)
- [x] Broad universes: `crypto top15` (most 24h volume on Coinbase) and `stocks SPY QQQ AAPL NVDA TSLA active15`
- [x] Manual paper trades: `tradebot buy`, `tradebot sell <id>`, `tradebot positions`; Discord alert on every entry/exit
- [x] `tradebot backtest-history`: first 14-day results in `docs/research/OPEN_SOURCE_BOTS.md`
- [x] First explore-mode paper trades opened within 2 minutes of the restart (5 crypto); stocks start Monday
- [x] **Crypto fee rate**: set to Alpaca's tier-1 taker fee, `CRYPTO_FEE_RATE=0.0025` (0.25%/side;
      the bot uses market orders). Stocks: `STOCK_FEE_RATE=0` (Alpaca is commission-free). (2026-12-19)

### Data-gathering sprint (2026-12-19 to 2027-01-02)
- [x] Universes widened to `crypto top50` and `stocks SPY QQQ AAPL NVDA TSLA active50`
      (crypto replaced on 2026-12-20 by a fixed 10-coin list, see below)
- [x] Paper profit goal on the dashboard: `GOAL_PROFIT=10000` over 14 days from 2026-12-19 (progress, pace, per-day needed)
- [x] Dashboard works on a phone: goal tracker, open-position cards (stop / entry / now / target), live open P&L
- [x] Strategy J, ceiling target: buy the bounce off the average floor, sell everything at the average ceiling
      (mean of the last 5 swing highs). Stocks on 5-min bars, crypto on 1-hour bars.
- [x] Profit lock (explore): 75% of the way to the target, the stop moves up to bank half the move
- [x] Copy-trading research: `docs/research/COPY_TRADING.md` (Fomo has no API; Hyperliquid is the copyable source)
- [x] Stocks autopilot trades on Alpaca paper (`TRADEBOT_STOCK_BROKER=alpaca`), so stock trades show on alpaca.markets
- [x] Crypto tuning after the first 51 paper trades (2026-12-20; 9 wins, −$98.87, $87 of it fees):
      E (EMA cross), H (MACD cross) and G (Bollinger bounce) are off for crypto via `TRADEBOT_CRYPTO_SETUPS=BCFIJ`
      (unset it to turn them back on); crypto in explore needs a target worth 2R after round-trip fees again
      (stocks still only need to beat fees). B/F/I aimed for exactly 2R before fees, so they couldn't pass:
      since 2026-12-20 their crypto targets are widened to exactly 2R after fees (`widen_targets_for_fees`,
      explore only). J's chart-level ceiling, manual trades and TradingView alerts keep their own targets.
- [x] Kill-switch check: both kills (2026-12-19 12:45 UTC, 2026-12-20 10:25 UTC) were the explore profile's
      automatic 15-losing-trades-a-day limit, not the 5% dollar limit (day P&L was −$55 and −$26) or a manual kill.
- [x] Crypto coin list (2026-12-20): `TRADEBOT_CRYPTO_COINS` = BTC, ETH, SOL, XRP, ZEC, HYPE, NEAR, VVV, TAO, DOGE
      (-USD), replacing `top50`; the autopilot spec is now just `crypto`. Liquidity floor
      `CRYPTO_MIN_VOLUME_USD=5000000`: a coin under $5M of 24h Coinbase volume is skipped at scan time (logged once
      per change, volumes refresh hourly). Open positions in dropped coins are still managed until they exit.
- [x] Live phone charts: Overview → "Live prices", last 24 h of 5-minute prices for the crypto coins and every open
      position (entry / stop / target lines), refreshed every 15 s via `GET /api/live` (read-only, cached).
      Checked at 400 px wide: no sideways scrolling.
- [x] Dashboard listens on the home network (`DASHBOARD_HOST=0.0.0.0`); http://192.168.4.24:8787 answers.
      Pause / resume / kill and `/webhook` all refuse a wrong or missing secret (HTTP 401).
- [x] Firewall (2026-12-20): Ethernet network set to Private; inbound rule "tradebot dashboard 8787" (TCP 8787,
      Private only); the two broad `pythonw.exe` Public allow rules removed. Phone URL: http://192.168.4.24:8787
- [x] Reserve 192.168.4.24 for this PC in the router: done in the eero app (2026-12-20); the PC kept .24.
      Open issue, parked by you: right after the reservation the phone couldn't load the dashboard, though the PC
      itself answers on http://192.168.4.24:8787, firewall rule on, network Private (check the phone's Wi-Fi/VPN).
- [x] **Copy trading (setup K).** ✅ 2026-12-20. `COPY_ADDRESSES=auto`: the daemon follows the Hyperliquid
      leaderboard's 10 steadiest accounts (refreshed daily) and copies their *new longs* in our coins into the
      `coinbase` paper account, through the same risk gate; closes when the leader closes. Each leader gets its own
      `K: copy 0x....` row in `journal stats`. Details: docs/research/COPY_TRADING.md.

## To do: needs you

- [x] **Move the journal out of OneDrive.** ✅ 2026-12-20. The live journal is now
      `C:\tradebot-data\journal.db` (`TRADEBOT_JOURNAL` in `.env`). Copied while the task was stopped,
      integrity check ok, same 51 trades / 0 open before and after. The old file is kept in the project
      folder as `journal.db.old-onedrive` (git-ignored); delete it once you are happy. Back up
      `C:\tradebot-data\journal.db` by copying it once a week (stop the task first, or copy while idle).
- [x] **Start at boot.** ✅ 2026-12-20. The task now has an "At startup" trigger (1 min delay) plus the old logon
      trigger, and runs "whether user is logged on or not" as S4U (no password stored; internet works, network
      drives don't). It runs in the background session (no window); restart it with
      `schtasks /End /TN "tradebot daemon"` then `schtasks /Run /TN "tradebot daemon"` (no admin needed).
- [x] **Tunnel for TradingView alerts.** ✅ 2026-12-20. cloudflared 2026.12.2 installed (winget, Cloudflare-signed).
      `TRADEBOT_TUNNEL=quick` makes the supervisor run `tradebot tunnel`: a free Cloudflare quick tunnel
      (no account) to a webhook-only listener on 127.0.0.1:8788 (`WEBHOOK_PUBLIC_PORT`). Through it only
      `POST /webhook` (secret required) and a bare `/health` answer; dashboard, prices and controls return 404.
      The https://…trycloudflare.com address **changes on every restart**: the new one goes to Discord and to
      `C:\tradebot-data\tunnel_url.txt`. Tested from the internet side: wrong secret 401, signed alert accepted.
- [x] **TradingView charts + alert format (2026-12-21).** Dashboard Charts tab (key 7) embeds TradingView's
      live chart for every coin, held position and stock. The webhook now accepts TradingView tickers
      (COINBASE:BTCUSD, BYBIT:ETHUSDT, NASDAQ:AAPL), Pine Script strategy alerts
      (`{"secret": "...", "order": {{strategy.order.alert_message}}}`) and answers sell/exit alerts "ignored".
      Fixed: ZEC/XRP/HYPE/... alerts were treated as stocks. Set-up guide: docs/TRADINGVIEW.md.
- [ ] **TradingView alerts: needs you.** Create an alert in TradingView with "Webhook URL" = the address from
      Discord and the JSON message from the chat (needs a paid TradingView plan with 2-factor sign-in on).
      Update the URL in your alerts whenever Discord posts a new one. For a fixed address later: a named
      Cloudflare tunnel (free Cloudflare account + a domain).

---

## 🏁 FINISH LINE: READY TO DEPLOY ✅ REACHED 2026-12-18

All boxes under "Done" are checked and **Phone alerts** is done. At that point the bot is deployed:
paper only, 24/7, with alerts.

---

## After the finish line: paper trading test on live market data

The goal is data: real decisions on real prices, with no money at risk.

1. **Trend sleeves (Setup D):** already running in the daemon. Crypto decides just after 00:05 UTC each day,
   SPY 10 minutes before the US close. Orders go to the Alpaca paper account.
2. **Day-trading setups A–C:** running since 2026-12-18 as paper autopilots under the same scheduled task
   (`TRADEBOT_AUTOPILOTS` in `.env`): crypto (10 coins, setups B/C/F/I/J plus K copy trades) on the local
   Coinbase simulator, stocks SPY QQQ AAPL NVDA TSLA + 50 most active on Alpaca paper (since 2026-12-20). Watch `autopilot-crypto.log` / `autopilot-stocks.log`. First day: several
   BTC/ETH VWAP-pullback signals, all blocked because the stop was too tight to clear 0.5%/side fees.
3. **Review weekly:** `tradebot journal stats` (win rate, average win/loss in R, expectancy per setup),
   `tradebot journal events`, and the dashboard's Trades and Log tabs. Log your own manual trades with
   `tradebot journal add`.
4. **Exit criteria (rulebook):** 20+ paper entries per setup before judging a setup; Setup D needs months
   of forward data because it trades rarely (about 32 trades in 3.5 years of replay).

Real-money trading stays off in v0.1. Turning it on would be a separate code change and your decision,
only after the rulebook's stage gates are met on this paper data.
