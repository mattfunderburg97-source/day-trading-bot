# Out-of-sample strategy results

### AAPL  (tuned 2016-01-14→2022-02-28, tested 2022-03-01→2026-12-11)

| Strategy (params picked in-sample) | OOS CAGR | OOS Sharpe | OOS Max DD | Trades | Win % | Median OOS Sharpe, all params | OOS Sharpe @2x costs | OOS Sharpe vol-targeted |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| buy_hold  | +16.9% | 0.70 | 33% | 0 | 0% | 0.70 | 0.70 | 0.63 |
| trend_sma {"n": 20} | +11.1% | 0.65 | 27% | 54 | 44% | 0.49 | 0.59 | 0.80 |
| donchian {"entry": 20, "exit": 10} | +7.9% | 0.56 | 17% | 26 | 50% | 0.56 | 0.53 | 0.44 |
| sma_cross {"fast": 10, "slow": 50} | +8.5% | 0.54 | 24% | 17 | 35% | 0.44 | 0.52 | 0.45 |
| rsi2_reversion {"entry": 20, "trend_n": 200} | +4.0% | 0.39 | 21% | 66 | 64% | 0.42 | 0.27 | 0.14 |
| ema_trend_volnorm {"fast": 10, "slow": 50} | +2.4% | 0.26 | 15% | 17 | 24% | 0.26 | 0.24 | 0.14 |
| tsmom {"lookbacks": [126]} | +2.7% | 0.23 | 39% | 26 | 31% | 0.45 | 0.20 | 0.11 |

### BTC-USD  (tuned 2018-09-18→2023-05-15, tested 2023-05-16→2026-12-13)

| Strategy (params picked in-sample) | OOS CAGR | OOS Sharpe | OOS Max DD | Trades | Win % | Median OOS Sharpe, all params | OOS Sharpe @2x costs | OOS Sharpe vol-targeted |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| ema_trend_volnorm {"fast": 10, "slow": 50} ✅ | +18.9% | 0.89 | 19% | 14 | 36% | 0.72 | 0.77 | 0.88 |
| sma_cross {"fast": 10, "slow": 50} ✅ | +21.4% | 0.77 | 41% | 16 | 44% | 0.48 | 0.65 | 0.73 |
| donchian {"entry": 55, "exit": 20} ✅ | +17.7% | 0.73 | 40% | 14 | 36% | 0.73 | 0.61 | 0.67 |
| tsmom {"lookbacks": [63, 126, 252]} ✅ | +19.3% | 0.69 | 40% | 10 | 10% | 0.71 | 0.56 | 0.62 |
| trend_sma {"n": 100} ✅ | +17.8% | 0.66 | 39% | 28 | 14% | 0.71 | 0.47 | 0.58 |
| buy_hold  | +17.0% | 0.57 | 65% | 0 | 0% | 0.57 | 0.57 | 0.46 |
| rsi2_reversion {"entry": 10, "trend_n": 100} | +0.4% | 0.11 | 21% | 32 | 62% | 0.11 | -0.32 | -0.05 |

### ETH-USD  (tuned 2018-09-18→2023-05-15, tested 2023-05-16→2026-12-13)

| Strategy (params picked in-sample) | OOS CAGR | OOS Sharpe | OOS Max DD | Trades | Win % | Median OOS Sharpe, all params | OOS Sharpe @2x costs | OOS Sharpe vol-targeted |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| sma_cross {"fast": 10, "slow": 50} ✅ | +19.5% | 0.63 | 47% | 16 | 38% | 0.42 | 0.54 | 0.52 |
| ema_trend_volnorm {"fast": 20, "slow": 100} ✅ | +11.0% | 0.50 | 36% | 9 | 22% | 0.50 | 0.44 | 0.51 |
| buy_hold  | -6.0% | 0.22 | 73% | 0 | 0% | 0.22 | 0.22 | 0.18 |
| rsi2_reversion {"entry": 5, "trend_n": 100} | +0.6% | 0.11 | 13% | 10 | 40% | 0.15 | -0.06 | 0.01 |
| trend_sma {"n": 20} | -5.1% | 0.10 | 52% | 68 | 21% | 0.46 | -0.25 | 0.13 |
| donchian {"entry": 20, "exit": 10} | -4.4% | 0.05 | 54% | 29 | 34% | 0.52 | -0.13 | 0.12 |
| tsmom {"lookbacks": [126]} | -11.7% | -0.08 | 65% | 13 | 31% | 0.09 | -0.14 | -0.04 |

### SPY  (tuned 2016-01-14→2022-02-28, tested 2022-03-01→2026-12-11)

| Strategy (params picked in-sample) | OOS CAGR | OOS Sharpe | OOS Max DD | Trades | Win % | Median OOS Sharpe, all params | OOS Sharpe @2x costs | OOS Sharpe vol-targeted |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| trend_sma {"n": 100} ✅ | +10.0% | 0.90 | 13% | 18 | 50% | 0.81 | 0.87 | 0.88 |
| ema_trend_volnorm {"fast": 30, "slow": 150} ✅ | +7.6% | 0.80 | 9% | 5 | 80% | 0.80 | 0.79 | 0.75 |
| buy_hold  | +12.3% | 0.75 | 22% | 0 | 0% | 0.75 | 0.75 | 0.80 |
| tsmom {"lookbacks": [21, 63]} | +7.1% | 0.74 | 17% | 24 | 46% | 0.82 | 0.67 | 0.80 |
| rsi2_reversion {"entry": 20, "trend_n": 200} | +4.6% | 0.65 | 7% | 77 | 68% | 0.94 | 0.43 | 0.71 |
| donchian {"entry": 55, "exit": 50} | +6.1% | 0.60 | 20% | 7 | 71% | 0.69 | 0.59 | 0.72 |
| sma_cross {"fast": 20, "slow": 50} | +4.0% | 0.40 | 23% | 11 | 55% | 0.73 | 0.38 | 0.55 |

✅ = beat buy-and-hold on BOTH Sharpe and max drawdown out-of-sample.
