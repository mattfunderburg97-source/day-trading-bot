# day-trading-bot (tradebot v0.1)

A **paper trading** bot that turns the *Day Trading Rulebook v0.1* into code:

- **Scanner** for the three allowed setups: A) Opening range breakout (stocks), B) VWAP pullback (stocks + crypto), C) Range support bounce (crypto).
- **Order gateway** that is the only path to a broker. Every idea, whether from the scanner, Claude, or Matthew, goes through hard risk checks: PASS or BLOCK, with reasons written to the journal.
- **Broker adapters:** a local paper simulator, a **Webull sandbox** adapter (locked to test hosts), and a **Coinbase** adapter that is read-only plus dry-run.
- **Trade journal** (SQLite) with the rulebook's columns, R-multiples, per-setup expectancy, CSV export, and a command for logging trades you place by hand.

> **No live trading in this version.** `LIVE_TRADING_ENABLED = False`, the gateway refuses any broker that is not paper/sandbox/dry-run, the Webull adapter refuses non-test endpoints, and the Coinbase adapter has no live order path at all. Claude never holds keys: they live in a `.env` on your machine.

Not financial advice. Most new day traders lose money; this exists to practice the process safely.

## Install

```bash
git clone <this repo> && cd day-trading-bot
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev,stocks]"         # add ,webull and/or ,coinbase when you set those up
cp .env.example .env                   # then edit .env on your machine only
pytest                                 # 66 tests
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
| Session | stock entries 9:45–15:30 ET weekdays; ORB exits by 11:30; flatten 15:55 | BLOCK / exit |
| Trades per day | 4 | BLOCK |
| Losing trades per day | 3 | BLOCK + kill switch |
| Daily loss | 1.5% of start-of-day equity | BLOCK + kill switch |
| Weekly loss | 4% | BLOCK |
| Drawdown from peak | 10% | BLOCK |
| Open positions | 2 per account, one per symbol | BLOCK |
| Tilt check | 2 losses in a row → 15-minute pause | BLOCK until it passes |
| Stops | can only be tightened, never widened | error |

Position management: half off at 2R and stop to entry, rest at the setup's final target; 8-hour time stop for setup C. When one bar touches both stop and target, the simulator assumes the stop (pessimistic). Limits are rebuilt from the journal at startup, so restarting the bot does not reset the day.

## Setting up the broker keys (you do this; never paste keys into chat)

**Webull sandbox (paper):**
1. Apply for OpenAPI access in your Webull account ([developer.webull.com](https://developer.webull.com/apis/docs)) and create a **test environment** app key and secret.
2. Put them in `.env` as `WEBULL_APP_KEY` / `WEBULL_APP_SECRET`, set `WEBULL_ENDPOINT` to the sandbox/test host from the portal (it must contain `sandbox`, `uat` or `test`, or the bot refuses it), then run `pip install -e ".[webull]"` and `tradebot webull-check`.
3. Put the returned paper `account_id` in `WEBULL_ACCOUNT_ID`.

**Coinbase (optional, read-only):** create a CDP API key on Coinbase Developer Platform with **View** permission only (no Trade, never Transfer), put it in `COINBASE_API_KEY` / `COINBASE_API_SECRET`, `pip install -e ".[coinbase]"`, then `tradebot coinbase-balances`. Crypto market data needs no key: it uses Coinbase's public candles endpoint.

## Layout

```
tradebot/
  config.py         rulebook numbers + LIVE_TRADING_ENABLED=False
  models.py         Bar, Signal, OrderPlan, Decision, Fill
  indicators.py     EMA, session VWAP, resampling, ET helpers
  setups/           orb.py, vwap_pullback.py, range_bounce.py
  risk.py           AccountState (rebuilt from journal) + RiskManager (PASS/BLOCK + sizing)
  gateway.py        submit -> risk -> approval -> broker -> journal; exits, stop moves, kill switch
  brokers/          paper.py, webull_sandbox.py, coinbase.py
  data/             coinbase_public.py (no key), stocks.py (yfinance), csv_source.py
  journal.py        SQLite trades + audit events, stats, CSV export
  engine.py, cli.py
tests/              66 tests, all offline
```

## Known limits of v0.1 (read before trusting it)

- **Not yet run against real APIs.** The Coinbase public candles parser and the Webull adapter are tested with fakes built from the published docs. The first `tradebot scan crypto` and `tradebot webull-check` on your machine are the real test; small fixes are likely.
- **Webull sandbox fills are asynchronous.** The journal records the order at its limit price; it does not yet reconcile against the actual sandbox fill.
- **Stock data** comes from yfinance (free, delayed, unofficial). ORB's "pre-market volume well above normal" check is not implemented (needs pre-market data); the 2% gap check is.
- **No news calendar** yet, so the "no entries 5 minutes around CPI/FOMC" rule is on you.
- **Fees matter a lot on crypto.** At Coinbase's intro 0.50%/side, a 2R move on a 0.3% stop loses money after fees. The fee-adjusted 2R rule blocks those trades, so on 5-minute crypto charts most VWAP pullbacks will be skips. That is the rule working, not a bug. Lower fee tiers or wider-stop setups (like C) are where crypto trades can pass.

## Roadmap

1. First run on your machine: `scan crypto`, `webull-check`, fix anything the real APIs disagree with.
2. Paper trade 20+ entries per setup (rulebook), weekly `journal stats` review.
3. Webull fill reconciliation; news-calendar blackout; Slack or phone approvals instead of terminal y/N.
4. Only after the rulebook's stage gates: live, approval-only.
