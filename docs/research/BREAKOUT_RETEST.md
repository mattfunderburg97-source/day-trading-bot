# Setup K: breakout-retest, first backtest (2026-12-21)

**Source idea:** a short video's "ceiling breakout retest": a resistance tested several times,
a breakout on high volume, *no* entry on the breakout, wait for price to come back to the old
ceiling, enter on a confirmation candle with a tight stop under the retest.

**Code:** `tradebot/setups/chart.py::breakout_retest` (letter K). Ceiling = highest high of the
100 bars before the breakout with 2+ swing-high touches; breakout = first close above it on
>= 1.5x the 20-bar average volume; retest = a low back inside max(0.3 ATR, 0.2%) of the ceiling
within 24 bars, no close below it; confirmation = green close above the previous high and above
the ceiling, pullback volume lighter than the breakout; stop 0.25 ATR under the retest low;
target = measured move (ceiling + base height), at least 1.5R. Crypto runs it on 1-hour bars.

**Method.** Signal-level test: each signal is played forward until stop, target or a time limit
(48 h crypto, about 5 trading days stocks), fees charged both sides (0.25%/side crypto, 0 stocks).
Compared with **K-now** (the same breakout of the same tested ceiling, bought immediately) and
**I** (20-bar Donchian breakout). Data: Coinbase 1-hour candles for BTC ETH SOL XRP ZEC HYPE NEAR
VVV TAO DOGE (Dec 2025 - Dec 2026); Yahoo 5-minute bars for SPY QQQ AAPL NVDA TSLA (60 days);
Yahoo 1-hour bars for 15 large stocks (2 years).

| Market | Strategy | Signals | Win % | Avg R before fees | Avg R after fees |
|---|---|---|---|---|---|
| Crypto 1h, 1 year, 10 coins | **K retest** | 39 | 26% | -0.25 | -0.59 |
| | K-now | 111 | 15% | -0.27 | -0.76 |
| | I Donchian | 2138 | 37% | +0.09 | -0.26 |
| Stocks 5m, 60 days, 5 names | **K retest** | 17 | 65% | +1.26 | +1.26 |
| | K-now | 21 | 29% | +0.19 | +0.19 |
| | I Donchian | 450 | 30% | -0.12 | -0.12 |
| Stocks 1h, 2 years, 15 names | **K retest** | 70 | 24% | -0.19 | -0.19 |
| | K-now | 156 | 25% | -0.17 | -0.17 |
| | I Donchian | 2314 | 38% | +0.11 | +0.11 |
| &nbsp;&nbsp;first year | K retest | 34 | 32% | +0.01 | |
| &nbsp;&nbsp;second year | K retest | 36 | 17% | -0.37 | |

Through the real paper gateway (explore profile, half at 2R, trailing / profit-lock stops):
crypto K 10 trades, -$21 on $3,000 (38 of 48 signals blocked, mostly by the 2R-after-fees
rule); stocks 5m K 9 trades, +$1.87 on $10,000.

**Findings**
- **No reliable edge.** The only positive result (stocks, 5-minute, +1.26R) rests on 17 trades
  in 60 days and did not carry over to 2 years of hourly stock data (-0.19R), where the two
  halves disagree (+0.01R, then -0.37R).
- **Waiting for the retest is not clearly better than buying the breakout.** It helps on crypto
  and on the 5-minute stock sample; it is a wash on hourly stocks.
- **Crypto:** negative before fees; with 0.25%/side it is clearly losing. Keep K off crypto.
- **It is rare:** about 40 crypto signals a year across 10 coins on 1-hour bars, about 2 a week
  across 5 stocks on 5-minute bars. Months of paper trading are needed before 30+ trades exist.

**Recommendation:** run K on the **stock** paper autopilot only (no fees, low frequency), keep
it out of `TRADEBOT_CRYPTO_SETUPS`, and judge it again after 30+ paper trades. Not a
real-money candidate on this evidence.
