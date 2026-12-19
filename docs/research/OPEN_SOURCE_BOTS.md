# What the open-source bots do, and what we took (2026-12-19)

Goal: stop reinventing the wheel. We looked at the free, open-source bots people actually run
and added the features that make them useful. **No code was copied**: some of these projects
are GPL-licensed, which would bind this whole repo. The features below are written fresh for
this bot, following the same ideas.

## The bots

| Bot | What it is | Fit for us |
|---|---|---|
| **Freqtrade** | The most popular open-source crypto bot (Python). Strategy classes, dry-run, backtesting, hyperopt, pairlists, protections, Telegram/webhook control, web UI. | Best match: most of what we added follows its design. |
| **Jesse** | Python research/backtesting framework with a clean strategy API. | Same idea as our setups: small functions with entry, stop, target. |
| **Hummingbot** | Market making and arbitrage across many exchanges. | Not our style (we take directional trades), skipped. |
| **OctoBot** | Visual/no-code bot with TradingView signal support. | We already accept TradingView alerts on `/webhook`. |

## Features added

| Freqtrade-style feature | Ours |
|---|---|
| Dry-run / paper | Already had it (and live trading is off in code). |
| Strategy library (sample strategies) | `tradebot/setups/chart.py`: **E** EMA 9/21 cross (above EMA 50), **F** RSI(14) back above 30, **G** Bollinger lower-band bounce, **H** MACD cross (above EMA 50), **I** Donchian 20-bar breakout with volume. Same exits for all: stop 1.5 ATR, target 2R. Crypto runs them on 15-minute bars, stocks on 5-minute. |
| Pairlists (`VolumePairList`) | `tradebot/universe.py`: `topN` = N Coinbase USD pairs with the most 24h dollar volume (stablecoins skipped); `activeN` = Alpaca's N most active stocks at $5+. Refreshed hourly, mixed with any symbols you name. |
| Trailing stop | Explore profile: once a trade is 1R up, the stop trails 1R below the high. Only ever raises. |
| Protections | Already had them (daily/weekly loss limits, drawdown halt, tilt cooldown, kill switch); the explore profile loosens them. |
| `forcebuy` / `forceexit` | `tradebot buy crypto DOGE-USD --stop-pct 2 --target-r 2`, `tradebot sell <id>`, `tradebot positions`. |
| Telegram/Discord trade messages | Every autopilot and manual paper entry/exit goes to `NOTIFY_URL` (`TRADE_ALERTS=0` turns it off). |
| Backtesting on downloaded data | `tradebot backtest-history crypto BTC-USD ETH-USD --days 14` (Coinbase public candles; stocks from Alpaca IEX). In-memory journal: never touches the real one. |
| Config profiles | `TRADEBOT_RISK_PROFILE=explore` (loose paper gates) vs `strict` (rulebook v0.1). |

Not added (yet): hyperopt (automatic parameter search; easy to overfit on two weeks of data),
short selling, a web strategy editor, machine learning (FreqAI).

## First backtest: last 14 days, explore profile, real history

Stocks (SPY QQQ AAPL NVDA TSLA, 10 sessions, no fees):

| setup | n | win% | exp R |
|---|---|---|---|
| B VWAP pullback | 10 | 60% | +0.10 |
| E EMA cross | 19 | 58% | +0.51 |
| F RSI reversion | 31 | 42% | -0.29 |
| G Bollinger bounce | 60 | 43% | -0.10 |
| H MACD cross | 26 | 42% | +0.01 |
| I Donchian breakout | 35 | 57% | +0.21 |
| **all** | 181 | 48% | +0.02 |

Crypto (BTC ETH SOL), by fee per side:

| setup | exp R at 0.5% | at 0.25% | at 0.1% |
|---|---|---|---|
| B VWAP pullback | -0.54 | -0.30 | -0.03 |
| E EMA cross | -0.57 | -0.42 | -0.26 |
| F RSI reversion | -0.38 | -0.04 | +0.19 |
| G Bollinger bounce | -0.53 | -0.44 | -0.25 |
| H MACD cross | -0.60 | -0.42 | -0.24 |
| I Donchian breakout | -0.41 | -0.13 | +0.10 |
| **all** | -0.51 | -0.31 | -0.11 |

What it says (two weeks is a tiny sample, so treat this as a first look, not a verdict):
- **Fees decide crypto day trading.** At 0.5% a side every strategy lost; at 0.1% two were positive.
  Find your real fee and set `CRYPTO_FEE_RATE`. Lower-fee venues or holding trades longer
  (bigger moves per trade) matter more than which indicator you use.
- Stocks (no commission) were roughly break-even overall, with EMA cross and Donchian breakout
  the best of this short window.
- Next: let the paper autopilots run, then compare each setup's live paper stats
  (`tradebot journal stats`) with these backtests after 20+ trades each.

Sources: [Freqtrade docs (configuration, protections, hyperopt)](https://codeclimate.com/github/freqtrade/freqtrade/docs/configuration.md/source),
[Freqtrade protections](https://codeclimate.com/github/freqtrade/freqtrade/docs/includes/protections.md/source),
[CoinLedger: best open-source trading bots](https://coinledger.io/tools/the-best-open-source-and-free-crypto-trading-bots),
[Gainium: open-source bots](https://gainium.io/best/open-source),
[WunderTrading: Hummingbot alternatives](https://wundertrading.com/journal/en/best-hummingbot-alternatives).
