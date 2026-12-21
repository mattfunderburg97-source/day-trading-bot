# day-trading-bot (tradebot v0.1)

A **paper trading** bot that turns the *Day Trading Rulebook v0.1* into code:

- **Scanner** for the three allowed setups: A) Opening range breakout (stocks), B) VWAP pullback (stocks + crypto), C) Range support bounce (crypto).
- **Setup D: Daily trend** sleeves (BTC, ETH, SPY) on their own paper accounts, using the rules that held up out-of-sample in [`docs/research/RESEARCH.md`](docs/research/RESEARCH.md) (2023–2026: Sharpe 1.18, max drawdown 11%, vs buy-and-hold 0.60 / 36%; read the caveats there).
- **24/7 daemon** (`tradebot daemon`): trend decisions on schedule, stop watching, TradingView alerts through a webhook, phone alerts, heartbeat file.
- **Research toolkit** (`tradebot/research/`): causal signals, a cost-aware daily backtester and out-of-sample studies on the price history in `data/history/`.
- **Order gateway** that is the only path to a broker. Every idea, whether from the scanner, Claude, or Matthew, goes through hard risk checks: PASS or BLOCK, with reasons written to the journal.
- **Broker adapters:** a local paper simulator, an **Alpaca paper** adapter (locked to `paper-api.alpaca.markets`), a **Webull sandbox** adapter (locked to test hosts), and a **Coinbase** adapter that is read-only plus dry-run.
- **Trade journal** (SQLite) with the rulebook's columns, R-multiples, per-setup expectancy, CSV export, and a command for logging trades you place by hand.

> **No live trading in this version.** `LIVE_TRADING_ENABLED = False`, the gateway refuses any broker that is not paper/sandbox/dry-run, the Webull adapter refuses non-test endpoints, and the Coinbase adapter has no live order path at all. Claude never holds keys: they live in a `.env` on your machine.

Not financial advice. Most new day traders lose money; this exists to practice the process safely.

## How it runs today (paper only, updated 2026-12-21)

One Windows scheduled task ("tradebot daemon", starts at boot) runs `deploy/run_forever.py`, which keeps
these alive and restarts any that stop. Settings live in `.env`; `docs/DEPLOY_CHECKLIST.md` is the full log.

| Process | What it does | Where trades go |
|---|---|---|
| `daemon` | dashboard + webhook on port 8787 (home network), trend sleeves (Setup D), copy trading (K), heartbeat, Discord alerts | trend: **Alpaca paper**; copies: `coinbase` |
| `run crypto --auto` | 10 coins (`TRADEBOT_CRYPTO_COINS`), setups B C F I J, every bar | local Coinbase **simulator** (`coinbase`, $3k) |
| `run stocks … --auto` | SPY QQQ AAPL NVDA TSLA + 50 most active, all setups, 09:35–15:45 ET | **Alpaca paper** (`webull` account name, $10k) |
| `tunnel` | Cloudflare quick tunnel to a webhook-only port, for TradingView alerts | – |

- Journal: `C:\tradebot-data\journal.db` (`TRADEBOT_JOURNAL`). Dashboard: http://192.168.4.24:8787 (Charts tab = TradingView).
- Only stock and trend orders appear on alpaca.markets. Crypto day trades are simulated locally because
  Alpaca's crypto list and fees differ from Coinbase's.
- TradingView set-up: `docs/TRADINGVIEW.md`. Copy trading: `docs/research/COPY_TRADING.md`.

## Market scout (side project: watch-only, for trading by hand)

`tradebot scout` never places orders. It ranks what is moving so you can trade manually, with the
reasons shown: stocks in play (Alpaca top gainers/losers/most active, % change, gap, volume pace,
last 24 h of headlines), Coinbase crypto movers, futures for market mood (ES, NQ, oil, gold, VIX;
needs the `[stocks]` extra), and a **smart money** table of what Hyperliquid's most consistent
winners hold right now.

```bash
tradebot scout                  # one scan, printed + saved
tradebot scout --watch 5        # rescan every 5 min, Discord/ntfy alert when a new name enters the top 5
```

Each scan writes `scout.html` (also served by the daemon at `/scout`, phone-friendly),
`scout.json`, and `scout_tradingview.txt` (TradingView watchlist > Import list). Set
`TRADEBOT_SCOUT=5` in `.env` to have `run_forever.py` keep it running. Stocks need the Alpaca keys;
crypto, futures and smart money need none. How to use it day to day:
[`docs/MANUAL_TRADING_GUIDE.md`](docs/MANUAL_TRADING_GUIDE.md).

## Install

```bash
git clone <this repo> && cd day-trading-bot
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev,stocks]"         # add ,webull and/or ,coinbase when you set those up
cp .env.example .env                   # then edit .env on your machine only
pytest                                 # 136 tests, all offline
```

Python 3.10+. The core has no dependencies; extras pull in yfinance (stock bars), the Webull SDK, and the Coinbase SDK.

## Commands

```bash
tradebot scan crypto                      # BTC/ETH/SOL: trade cards or "skip: <why>" per setup
tradebot scan stocks NVDA AMD TSLA        # needs the [stocks] extra (yfinance, ~15 min delayed)
tradebot run crypto                       # loop: scan, ask you y/N per trade (card expires in 30 min), manage exits
tradebot run crypto --auto                # paper autopilot = rulebook stage 1
tradebot run stocks NVDA --broker webull  # route to the Webull SANDBOX instead of the local simulator
tradebot status                           # today's P&L, trades, losses, and CAN TRADE / BLOCKED with reasons
tradebot kill --reason "tilted"           # kill switch: no new entries today
tradebot journal add --asset stock --symbol NVDA --setup "A: ORB" --entry 140 --stop 139.3 --exit 141.4 --qty 20 --note "waited for 9:45"
tradebot journal stats                    # win rate, avg win/loss in R, expectancy per setup
tradebot journal events                   # audit log: every PASS/BLOCK/entry/exit/stop move/kill
tradebot journal export trades.csv
tradebot backtest bars.csv --symbol ETH-USD --asset crypto   # 5-minute CSV: ts,open,high,low,close,volume
tradebot trend --live                     # Setup D: each sleeve's target, position, sleeve equity, limits
tradebot daemon                           # 24/7: trend sleeves + dashboard at http://localhost:8787 + webhook + alerts (paper)
tradebot daemon --broker alpaca           # same, trend orders go to your Alpaca PAPER account
tradebot resume --account trend-crypto --reason "reviewed journal"   # after a drawdown halt
tradebot replay --journal replay.db --html replay.html   # run the real trend code over past prices (stress test + dashboard preview)
tradebot research                         # re-run the out-of-sample study -> docs/research/results.md
tradebot alpaca-check                     # tests your Alpaca paper keys (account status, buying power)
tradebot webull-check                     # tests your Webull sandbox keys (lists accounts)
tradebot coinbase-balances                # read-only, with a VIEW-only key
```

### Trading by hand while the bot is built

Log every trade you take yourself with `tradebot journal add`. It goes into the same journal with `who=Matthew`, so the weekly review compares your trades, Claude's approved trades and paper autopilot side by side, per setup. Use `--mistake` (early entry, no stop, moved stop, chased, oversized, off-plan symbol, revenge trade, held past time stop) and `--broke-rules` honestly; that is the data that improves the rulebook.

## Risk rules enforced in code (`tradebot/risk.py`, defaults in `tradebot/config.py`)

| Rule | Default | On breach |
|---|---|---|
| Risk per trade | 0.5% of account, sized from the stop, round-trip fees included | resized |
| Max position | 25% stocks / 20% crypto | resized (rounded down) |
| Stop | must exist and sit below entry (long-only) | BLOCK |
| Reward:risk | final target ≥ 2R, **and ≥ 2R after round-trip fees** | BLOCK |
| Universe | stocks $10–$300; crypto BTC/ETH/SOL vs USD/USDC | BLOCK |
| Session | stock entries 9:45–15:30 ET on NYSE trading days; ORB exits by 11:30; flatten 15:55. On 1pm early-close days every time moves 3 hours earlier (12:30 last entry, 12:55 flatten); holidays are closed | BLOCK / exit |
| Trades per day | 4 | BLOCK |
| Losing trades per day | 3 | BLOCK + kill switch |
| Daily loss | 1.5% of start-of-day equity | BLOCK + kill switch |
| Weekly loss | 4% | BLOCK |
| Drawdown from peak | 10% | BLOCK |
| Open positions | 2 per account, one per symbol | BLOCK |
| Tilt check | 2 losses in a row → 15-minute pause | BLOCK until it passes |
| Stops | can only be tightened, never widened | error |

**Setup D (daily trend) has its own rules** (`TrendRiskManager`, `TrendRiskConfig`), because 2R targets and a 15:55 flatten don't fit a position held for weeks. It trades on separate journal accounts (`trend-crypto`, `trend-stock`), so it never uses up the day-trading accounts' trades, positions or loss limits:

| Rule | Default |
|---|---|
| Universe | BTC-USD, ETH-USD, SPY; long only; no leverage |
| Sizing | target weight from the signal × sleeve allocation × account equity, compounded by the sleeve's own P&L |
| Trades | only when the target weight moves ≥ 5 points (no churn on price drift) |
| Disaster stop | 25% crypto / 12% SPY below entry; after a stop-out, wait for the signal to reset |
| Daily loss | 6% → kill switch |
| Drawdown | 40% → halted until `tradebot resume` after a human review |
| Kill switch | `tradebot kill` covers all four accounts |
| Timing | crypto just after the 00:05 UTC daily close; SPY 10 min before the close (13:00 closes included) |

Position management: half off at 2R and stop to entry, rest at the setup's final target; 8-hour time stop for setup C. When one bar touches both stop and target, the simulator assumes the stop (pessimistic). Limits are rebuilt from the journal at startup, so restarting the bot does not reset the day.

## Setting up the broker keys (you do this; never paste keys into chat)

**Webull sandbox (paper):**
1. Apply for OpenAPI access in your Webull account ([developer.webull.com](https://developer.webull.com/apis/docs)) and create a **test environment** app key and secret.
2. Put them in `.env` as `WEBULL_APP_KEY` / `WEBULL_APP_SECRET`, set `WEBULL_ENDPOINT` to the sandbox/test host from the portal (it must contain `sandbox`, `uat` or `test`, or the bot refuses it), then run `pip install -e ".[webull]"` and `tradebot webull-check`.
3. Put the returned paper `account_id` in `WEBULL_ACCOUNT_ID`.

**Alpaca (paper):**
1. Log in at [app.alpaca.markets](https://app.alpaca.markets) and switch to your **Paper** account (account menu, top left).
2. On the paper dashboard, find **API Keys** and click **Generate New Keys**. Copy the Key ID and Secret now; the secret is shown once.
3. Put them in `.env` as `APCA_API_KEY_ID` / `APCA_API_SECRET_KEY` and run `tradebot alpaca-check`.
4. To send trend orders there: `tradebot daemon --broker alpaca`, or set `TRADEBOT_TREND_BROKER=alpaca`.

The adapter refuses any host except `paper-api.alpaca.markets`. Stock entries also place a resting stop order at Alpaca as a backup to the bot's own stop checks.

**TradingView alerts:** set `WEBHOOK_SECRET` (16+ random characters) in `.env`, run `tradebot daemon`, and expose port 8787 through a tunnel (for example Cloudflare Tunnel); TradingView only posts to public HTTPS URLs. Alert message:

```json
{"secret": "<WEBHOOK_SECRET>", "id": "{{timenow}}-{{ticker}}", "symbol": "BTC-USD",
 "setup": "breakout", "entry": 64000, "stop": 63000, "target": 66500}
```

Every alert goes through the full rulebook risk check (stop, 2R after fees, limits, session). Duplicates by `id` are ignored, and requests are rate-limited.

**Dashboard:** while `tradebot daemon` runs, open `http://localhost:8787` (refreshes every 15 seconds). Tabs:

- **Overview**: trend accounts' value vs buy-and-hold, worst drops, anything that needs attention (blocked accounts, Alpaca mismatches, recent problems), markets at a glance, latest activity.
- **Markets**: each market's last 120 daily closes with its 100-day average, position, entry and disaster stop, target weight, last decision.
- **Accounts**: every account's limits, plus the **Alpaca paper check** (status, cash, buying power, positions, bot-vs-Alpaca position match, and whether Alpaca's market calendar agrees with the bot's holiday rules). Runs every 5 minutes when the Alpaca keys are set.
- **Trades**, **Log** (filter by trades / decisions / problems / controls, and search).
- **Controls**: **Pause** (no new trades or alerts until you resume, survives a restart; stops are still watched), **Resume**, **Check Alpaca now**, **Kill switch** (stops all four accounts for the day). Each asks for your `WEBHOOK_SECRET` and a confirmation.

**Keyboard shortcuts** (on by default, toggle in Controls): `1`–`6` tabs, `P` pause, `R` resume, `K` kill, `C` check Alpaca, `V` voice, `/` search log, `?` list. Every control still asks to confirm.

**Voice commands** (off by default, toggle in Controls or press `V`; Chrome or Edge on the bot's computer, the browser asks once for the microphone): "bot status" (reads the summary out loud), "show markets / trades / log / accounts / controls", "pause trading", "resume trading", "kill switch", "check alpaca", then "confirm" or "cancel"; "stop listening". Voice cannot place trades: buy/sell words are refused. Speech recognition in Chrome is processed by Google's servers; leave it off if you do not want that.

With Alpaca keys set, the daemon also takes stock prices from Alpaca's market data (`data.alpaca.markets`, IEX feed) instead of yfinance.

**Phone alerts:** set `NOTIFY_URL` to `https://ntfy.sh/<random-topic>` (install the ntfy app and subscribe) or a Discord webhook URL.

**Running 24/7 on your laptop:** `python deploy/run_forever.py` restarts the daemon after a crash; its output and any traceback go to `daemon.log`, restarts to `supervisor.log`. It also runs the paper autopilots listed in `TRADEBOT_AUTOPILOTS` in `.env` (for example `TRADEBOT_AUTOPILOTS=crypto | stocks SPY QQQ AAPL NVDA TSLA`), each restarted on its own and logging to `autopilot-crypto.log` / `autopilot-stocks.log`. On Windows, register a Task Scheduler task "At log on" that runs `.venv\Scripts\pythonw.exe deploy\run_forever.py` in the project folder (no console window, no time limit); `Stop-ScheduledTask` also stops the daemon and the autopilots. Use "At startup" instead only if you can run it as an admin with your password saved. launchd on macOS, or `deploy/tradebot.service` on Linux. Turn off sleep while plugged in. `heartbeat.json` shows the last loop time.

**Coinbase (optional, read-only):** create a CDP API key on Coinbase Developer Platform with **View** permission only (no Trade, never Transfer), put it in `COINBASE_API_KEY` / `COINBASE_API_SECRET`, `pip install -e ".[coinbase]"`, then `tradebot coinbase-balances`. Crypto market data needs no key: it uses Coinbase's public candles endpoint.

## Layout

```
tradebot/
  config.py         rulebook numbers + LIVE_TRADING_ENABLED=False
  models.py         Bar, Signal, OrderPlan, Decision, Fill
  indicators.py     EMA, session VWAP, resampling, ET helpers
  setups/           orb.py, vwap_pullback.py, range_bounce.py
  risk.py           AccountState (rebuilt from journal) + RiskManager (PASS/BLOCK + sizing) + TrendRiskManager
  gateway.py        submit -> risk -> approval -> broker -> journal; exits, stop moves, kill switch,
                    swing trades (scale_in / reduce), alert hook, drawdown resume
  trend.py          Setup D sleeves: signal -> target weight -> trades through the gateway
  daemon.py         the 24/7 loop (trend decisions, stop watch, webhook queue, heartbeat)
  webhook.py        HTTP: TradingView webhook, dashboard page + /api/state, /api/command (pause/resume/kill/sync), /health
  dashboard.py      dashboard data rebuilt from the journal; static/dashboard.html is the page
  alpaca.py         Alpaca paper: read-only client, stock market data, account/position/calendar check
  replay.py         history replay through the real trend code
  market_hours.py   NYSE holidays and early closes, computed by rule
  guards.py         bad-tick / spike filter;  notify.py  phone alerts (ntfy / Discord)
  research/         signals.py, backtest.py, research.py, portfolio_study.py
  brokers/          paper.py, alpaca_paper.py, webull_sandbox.py, coinbase.py
  data/             coinbase_public.py (no key), stocks.py (yfinance), csv_source.py
  journal.py        SQLite trades + audit events, stats, CSV export
  engine.py, cli.py
  setups/chart.py   E-J chart setups (EMA cross, RSI, Bollinger, MACD, Donchian, ceiling target)
  universe.py       topN / activeN symbol lists, crypto liquidity floor
  live.py           24 h price series for the dashboard's live charts (/api/live)
  copytrade.py      setup K: copy Hyperliquid leaders' new longs
  tunnel.py         Cloudflare quick tunnel for TradingView alerts
  scout.py          watch-only market scout: movers, news, futures, smart money, TradingView list
data/history/       daily prices for research and to seed the trend sleeves (BTC, ETH, SPY, AAPL)
docs/research/      RESEARCH.md (method, results, caveats) and results.md
deploy/             run_forever.py (restart on crash), tradebot.service (Linux)
tests/              200+ tests, all offline
```

## Known limits of v0.1 (read before trusting it)

- **Partly run against real APIs.** Coinbase public daily candles and Yahoo daily prices were pulled live on 2026-12-15 and drive `tradebot trend --live` and `tradebot daemon`. The Alpaca and Webull adapters are tested with fakes built from the published docs. The first `tradebot scan crypto` and `tradebot webull-check` on your machine are the real test; small fixes are likely.
- **Webull sandbox fills are asynchronous.** The journal records the order at its limit price; it does not yet reconcile against the actual sandbox fill.
- **Stock data** comes from yfinance (free, delayed, unofficial). ORB's "pre-market volume well above normal" check is not implemented (needs pre-market data); the 2% gap check is.
- **No news calendar** yet, so the "no entries 5 minutes around CPI/FOMC" rule is on you.
- **Fees matter a lot on crypto.** At Coinbase's intro 0.50%/side, a 2R move on a 0.3% stop loses money after fees. The fee-adjusted 2R rule blocks those trades, so on 5-minute crypto charts most VWAP pullbacks will be skips. That is the rule working, not a bug. Lower fee tiers or wider-stop setups (like C) are where crypto trades can pass.

- **Setup D's history is short.** The out-of-sample test covers May 2023 – Dec 2026 with 10–30 trades per market, and the crypto rule family was picked after seeing results. Forward paper trading is the real test. Stock prices for the SPY decision come from Alpaca when its keys are set, otherwise yfinance (delayed ~15 min).

## Roadmap

1. ~~First run on your machine~~ (done 2026-12-18).
2. Paper trade 20+ entries per setup (rulebook), weekly `journal stats` review. **Current stage.**
3. Webull fill reconciliation; news-calendar blackout; Slack or phone approvals instead of terminal y/N.
4. Only after the rulebook's stage gates: live, approval-only.

## Explore mode, strategy library and manual paper trades

Paper only. Set in `.env`:

```
TRADEBOT_RISK_PROFILE=explore     # loose paper gates; strict = rulebook v0.1
TRADEBOT_AUTOPILOTS=crypto top15 | stocks SPY QQQ AAPL NVDA TSLA active15
CRYPTO_FEE_RATE=0.005             # your real per-side fee
```

- Setups E–I (`tradebot/setups/chart.py`): EMA cross, RSI reversion, Bollinger bounce, MACD cross,
  Donchian breakout. Pick with `TRADEBOT_SETUPS=ABCEFGHI` (default: ABC strict, all explore).
- `topN` / `activeN` build the symbol list from volume (Coinbase) or most-active stocks (Alpaca), hourly.
- `tradebot buy crypto DOGE-USD --stop-pct 2 --target-r 2` / `tradebot buy stocks AAPL --stop 190 --target 200`,
  `tradebot positions`, `tradebot sell <id>`: manual paper trades through the same risk gate; the running
  autopilot manages their exits.
- `tradebot backtest-history crypto BTC-USD ETH-USD --days 14 [--setups EFGHI] [--profile explore]`
- Why these features: `docs/research/OPEN_SOURCE_BOTS.md`.

### Strategy J (ceiling target), profit goal and the phone dashboard

- **J: ceiling target** measures a channel: the *ceiling* is the average of the last 5 swing highs and
  the *floor* the average of the last 5 swing lows (over 120 bars). It buys when price dips into the bottom
  quarter of the channel and closes back up on a green bar, puts the stop under the dip, and sells
  everything automatically at the ceiling. Stocks use 5-minute bars, crypto uses 1-hour bars (bigger moves
  per trade, so fees take less of each one).
- **Profit lock** (explore profile): once a trade is 75% of the way to its final target, the stop moves up
  to lock in half of that move, on top of the trailing stop.
- **Goal tracker:** `GOAL_PROFIT`, `GOAL_START` and `GOAL_DAYS` in `.env` add a progress bar to the top of
  the dashboard: closed P&L plus open P&L, pace, and dollars per day still needed.
- **Phone:** the dashboard lays out for phones. To open it from a phone on the same Wi-Fi, set
  `DASHBOARD_HOST=0.0.0.0`, allow port 8787 in Windows Firewall (private networks only) and open
  `http://<this PC's IP>:8787`.
