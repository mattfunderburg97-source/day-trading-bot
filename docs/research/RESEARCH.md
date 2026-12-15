# Strategy research behind Setup D (daily trend)

**Bottom line:** On real daily data, simple trend-following cut losses sharply in crypto and somewhat in
SPY. It beat buy-and-hold on risk-adjusted return in crypto. The extra return is **not proven**: results
swing with parameter choice, and the test window (May 2023 to Dec 2026) holds only 10–30 trades per market.
Forward paper trading is the next real test.

## Data
Daily closes from Financial Modeling Prep (via the FMP connector): BTC-USD and ETH-USD 2018-01-01 → 2026-12-13
(3,269 days each); SPY and AAPL dividend-adjusted 2015-01-02 → 2026-12-11 (3,004 days each). No gaps. Large
moves found were real (for example March 2020). Stored in `data/history/`. QQQ was blocked by the FMP plan tier.

## Method (built to avoid fooling ourselves)
- Signals are causal: a test truncates history and confirms that past decisions never change.
- Stocks fill at the **next day's open**; crypto fills at the close (24/7 market). Costs per side:
  crypto 0.40%, stocks 0.05%.
- Parameters were tuned on the first 60% of history only. Results are reported on the last 40%, which the
  tuning never saw. "Median OOS Sharpe across all params" shows whether a strategy family is robust or
  only one lucky setting works.
- A replay test (`tests/test_trend.py`) runs 2 years of real BTC day by day through the **live trend
  runner, gateway and journal** and checks the result matches the backtester within 2%.

## Results (out-of-sample, the unseen data)
| Market | Best strategy (picked in-sample) | CAGR | Sharpe | Max drawdown | Buy & hold CAGR / Sharpe / Max DD |
|---|---|---:|---:|---:|---|
| BTC | EMA trend, vol-normalized (10/50) | +18.9% | 0.89 | 19% | +17.0% / 0.57 / 65% |
| ETH | SMA cross 10/50 | +19.5% | 0.63 | 47% | −6.0% / 0.22 / 73% |
| ETH | EMA trend, vol-normalized (20/100) | +11.0% | 0.50 | 36% | (same) |
| SPY | Price above 100-day average | +10.0% | 0.90 | 13% | +12.3% / 0.75 / 22% |
| AAPL | none beat buy & hold | | | | +16.9% / 0.70 / 33% |

- **Crypto trend-following works broadly:** on BTC, 5 of 6 families beat buy-and-hold on both Sharpe and
  drawdown. The median across all parameters also beat it (0.72 vs 0.57).
- **RSI(2) mean reversion fails in crypto** after costs (Sharpe about 0.1). On SPY its median is high (0.94)
  but costs and low time in the market limit it. Worth a second look on stocks only.
- **Single stocks (AAPL):** nothing helped. Don't bother trend-timing individual stocks.

## Combined portfolio (40% crypto split BTC/ETH, 60% SPY), May 2023 → Dec 2026
| Portfolio | CAGR | Sharpe | Max drawdown |
|---|---:|---:|---:|
| Buy & hold | +13.7% | 0.60 | 36% |
| Trend bot (settings from this study) | +15.5% | 1.18 | 11% |
| Textbook trend (50/200 golden cross, 200-day SPY; no tuning) | +6.4% | 0.42 | 24% |

**Caution:** I chose the crypto strategy family after seeing these results, so the "Trend bot" row is
flattered. The untuned textbook version earned *less* than buy-and-hold. In every version, the max
drawdown was much smaller (11–27% vs 36–71% since 2019).

## Fees matter (BTC strategy, same period)
| Cost per side | 0.10% | 0.25% | 0.40% | 0.60% | 1.20% |
|---|---:|---:|---:|---:|---:|
| CAGR / Sharpe | +21.3% / 0.99 | +20.1% / 0.94 | +18.9% / 0.89 | +17.3% / 0.83 | +12.6% / 0.65 |

Coinbase Advanced's US entry tier was reportedly 0.50% maker / 0.90% taker after a Sept 2026 change
(secondary sources; check your signed-in fee page). Use limit (maker) orders and a low-fee venue.

## Current signals (as of 2026-12-11/13)
All three researched sleeves are **in cash**: BTC (47,580) is 35% below its 100-day average, ETH 33% below,
SPY 7% below. The bot will buy when trends turn back up.

## Sources consulted
- Time-series momentum in crypto, comparative study: https://arxiv.org/pdf/2602.10785v1
- Technical trading rules in crypto and risk premiums: https://emerald.com/insight/content/doi/10.1108/JCMS-10-2021-0030
- EMA window sensitivity in walk-forward tests: https://arxiv.org/html/2602.10785v1
- RSI(2) practitioner tests: https://backtrex.com/en/backtests/connors-rsi-2-sp-500 , https://chartschool.stockcharts.com/table-of-contents/trading-strategies-and-models/trading-strategies/rsi-2
- Volatility-managed portfolios (Moreira & Muir): https://www.nber.org/papers/w22208 ; mixed replication summarized at https://people.duke.edu/~charvey/Research/Published_Papers/P135_The_impact_of.pdf
- Coinbase fee changes: https://cryptodaily.co.uk/2026/09/coinbase-advanced-fees-usdc-vip-tiers , https://help.coinbase.com/en/coinbase/trading-and-funding/advanced-trade/advanced-trade-fees

## The disaster stop (added when merging into tradebot)
Every Setup D entry carries a wide stop (crypto 25%, SPY 12% below entry) because the rulebook says no
position without a stop. Replaying 2019 → Dec 2026 through the live runner:

| Sleeve | No stop | 25% stop | 12% stop |
|---|---:|---:|---:|
| BTC (EMA 10/50 vol-norm) | x10.52 | x10.52 (never hit) | x10.52 (4 stop-outs) |
| ETH (EMA 20/100 vol-norm) | x10.25 | x9.46 (1 stop-out) | x6.91 (6 stop-outs) |
| SPY (100-day average) | x2.16 | x2.16 (never hit) | x2.16 (never hit) |

So the stop **never improved returns**; it is insurance against things the backtest can't contain (bad
data, an exchange failure, a gap the trend rule is too slow for). After a stop-out the sleeve waits for its
signal to go flat before buying again, so it doesn't pay fees twice on the same move.

ETH still had a ~55% drawdown in this window even with trend-following, which is why the trend
accounts' drawdown halt is 40% (a "something is broken" breaker). A halted account restarts only after a
human reviews the journal and runs `tradebot resume --account trend-crypto --reason "..."`.

Reproduce: `tradebot research` (writes `docs/research/results.md`) or
`python -m tradebot.research.research` and `python -m tradebot.research.portfolio_study`.
