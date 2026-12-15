# Trading bot: checkpoint 1 (overnight build, 2026-12-14)

_Paste this whole file into a Claude conversation to get suggestions or to continue the work._

## Project in one paragraph
A Python 24/7 trading bot for crypto, stocks, options and futures, to run on a personal laptop. It trades
**paper only** right now. It logs every order, fill, equity snapshot and event to SQLite and serves a local
dashboard. It takes TradingView webhook alerts. Strategies run identically in the backtester and the live
engine. Broker accounts: Webull, TradingView, FMP (data); crypto venue not chosen yet.
Code: `trading-bot/` (git, 67 tests passing; not pushed anywhere yet).

## What exists
| Area | Status |
|---|---|
| Engine loop (60s), crash-proof ticks, auto-restart supervisor | ✅ tested |
| Paper broker: slippage, fees, option ×100, futures margin, shorts only for futures, limit/stop orders | ✅ tested |
| Risk: order/position size caps, max positions, 3% daily-loss halt, 15% drawdown halt (survives restart) | ✅ tested |
| Market hours incl. NYSE holidays + 1pm early closes; CME futures hours | ✅ tested |
| State persistence (cash, positions, risk, strategy history), atomic writes, corrupt-file recovery | ✅ tested |
| Data guard: bad prints, unconfirmed >20% spikes, frozen feeds; feed circuit breaker | ✅ tested |
| TradingView webhook: secret, rate limit, duplicate-id suppression, symbol whitelist | ✅ tested |
| Phone alerts (ntfy.sh or Discord) on halts, errors, data problems | ✅ tested with mocks |
| Live price feeds: Coinbase public (crypto), FMP (stocks) | ⚠️ code + mocked tests; real hosts unreachable from build machine |
| Backtester + 7-signal library, out-of-sample research on real data | ✅ see research/RESEARCH.md |
| Live broker adapters (Webull, Coinbase) | ❌ stubs that refuse to start |
| Options chains/expiry, futures rolls | ❌ not started (options/futures only on simulated prices) |

## Bugs found and fixed tonight
1. **Webhook orders could fill on stale or bad prices.** Strategies were blocked during a frozen feed, but
   TradingView orders used the last known price. Now every order needs a price validated in the current tick.
2. **Dead data source stalled every loop** (5s timeout × each symbol). Added a back-off circuit breaker.
3. **Live sizing didn't match the backtester.** Fixed-dollar targets caused about 330 needless rebalancing
   trades over 2 years where the backtester made about 25. Live now compounds per sleeve and trades only when
   the target weight changes. A parity test against 2 years of real BTC passes.
4. **Strategies would never decide on 1pm early-close days.** The decision time is now relative to each day's close.
5. Earlier: a risk limit blocked all futures (1 MES is about $35k notional); simulated prices moved while
   markets were closed, creating fake weekend gaps.

## Research headline (details in research/RESEARCH.md)
- Out of sample (May 2023 to Dec 2026), a trend portfolio (40% BTC/ETH, 60% SPY): Sharpe **1.18 vs 0.60**,
  max drawdown **11% vs 36%**, CAGR 15.5% vs 13.7%. But an untuned textbook version earned *less* than
  buy-and-hold (Sharpe 0.42). **Drawdown reduction is robust; extra return is not proven.**
- Crypto trend-following broadly works; RSI(2) fails in crypto after fees; nothing beat holding AAPL.
- Fees: BTC strategy CAGR falls from 21% at 0.10% per side to 12.6% at 1.20%. Use maker/limit orders and a low-fee venue.
- Right now all researched sleeves are in **cash** (BTC, ETH and SPY are all below trend).

## Tasks for the owner (to unblock the next steps)
1. **Create a private GitHub repo** (for example `trading-bot`) and connect it to Claude Code so the code can be pushed
   and cloned onto the laptop. _Highest priority: the build machine is temporary._
2. **Allow these network hosts** in the Claude Code cloud environment settings, so real feeds can be tested from
   the build machine: `api.exchange.coinbase.com`, `financialmodelingprep.com`, `paper-api.alpaca.markets`,
   `data.alpaca.markets`, `api.webull.com`.
3. **Open a free Alpaca paper account** (email only) and add its API key in the environment's secrets. This gives
   realistic paper fills on real market data for stocks, options and crypto: the best next step before real money.
4. **Webull API:** in Webull → avatar → Developer Console → API Keys → *Apply for API Service*. Check which
   asset classes your US account gets. The sandbox is approved quickly. Don't paste keys in chat; add them as secrets.
5. **FMP API key** (FMP dashboard) into `.env` as `FMP_API_KEY` so the laptop gets real stock quotes.
6. **Phone alerts:** install the *ntfy* app, subscribe to a long random topic, and put `https://ntfy.sh/<topic>` in `.env` as `NOTIFY_URL`.
7. **Laptop:** tell me the OS (Windows/macOS) so I can write the exact start-on-boot setup. Turn off sleep when plugged in.
8. **TradingView:** webhooks need a paid plan plus a tunnel (Cloudflare Tunnel or ngrok). Decide whether TradingView alerts
   are a signal source you want, or whether the bot's own strategies are enough.
9. **Decisions:** (a) crypto venue: for automated trading the bot needs an exchange account with API keys. Keep long-term
   holdings in cold storage and only a trading float on the exchange. (b) How much capital per sleeve.
   (c) Comfort with the 3% daily / 15% total loss stops.

## Next tasks for Claude (proposed order)
1. Alpaca paper adapter (real data + realistic paper fills), then run the bot live-paper for 2–4 weeks.
2. Maker/limit order execution for target-weight sleeves (fees are the biggest drag found).
3. Daily summary alert + dashboard tab showing research vs live-paper performance side by side.
4. Webull adapter against Webull's sandbox once API access is approved.
5. Options: real chains, expiry handling, defined-risk only (for example covered calls, spreads); futures roll logic.
6. More research: RSI(2) on SPY only, volatility targeting on the portfolio level, walk-forward re-tuning.

## Questions to ask Claude when pasting this
- "Given these results, what would you change before trading real money?"
- "Which next task gives the most value for the least risk?"
- "Review the risk limits in config.yaml for a $X account."
