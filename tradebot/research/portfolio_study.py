"""Combine strategy sleeves into one portfolio over the common out-of-sample window.

Each sleeve gets a fixed share of starting capital; no rebalancing between sleeves (simple, honest).
    python -m tradebot.research.portfolio_study
"""
from __future__ import annotations

import json
from pathlib import Path

HISTORY_DIR = Path(__file__).resolve().parents[2] / "data" / "history"

from .backtest import load_bars, run, Result
from .research import COSTS
from .signals import SIGNALS

OOS_START = "2023-05-16"

PORTFOLIOS = {
    "Buy & hold (40% BTC/ETH, 60% SPY)": [("BTC-USD", "buy_hold", {}, 0.2), ("ETH-USD", "buy_hold", {}, 0.2),
                                           ("SPY", "buy_hold", {}, 0.6)],
    "Trend bot (same 40/60 split)": [("BTC-USD", "ema_trend_volnorm", {"fast": 10, "slow": 50}, 0.2),
                                     ("ETH-USD", "ema_trend_volnorm", {"fast": 20, "slow": 100}, 0.2),
                                     ("SPY", "trend_sma", {"n": 100}, 0.6)],
    # Control: textbook settings chosen WITHOUT looking at any results (golden cross / 200-day rule).
    "Textbook trend (no tuning, 40/60)": [("BTC-USD", "sma_cross", {"fast": 50, "slow": 200}, 0.2),
                                          ("ETH-USD", "sma_cross", {"fast": 50, "slow": 200}, 0.2),
                                          ("SPY", "trend_sma", {"n": 200}, 0.6)],
}


def sleeve(sym, fam, params):
    b = load_bars(HISTORY_DIR / f"{sym}.csv")
    i = next(k for k, d in enumerate(b.dates) if d >= OOS_START)
    w = SIGNALS[fam](b.close, **params)
    r = run(b.slice(i, len(b.close)), w[i:], f"{sym} {fam}", COSTS[b.continuous])
    return dict(zip(r.dates, r.equity))


def combine(spec):
    curves = [(sleeve(s, f, p), a) for s, f, p, a in spec]
    dates = sorted(set().union(*[c.keys() for c, _ in curves]))
    last = [1.0] * len(curves)
    eq = []
    for d in dates:
        for k, (c, _) in enumerate(curves):
            last[k] = c.get(d, last[k])          # forward-fill weekends/holidays for stock sleeves
        eq.append(sum(l * a for l, (_, a) in zip(last, curves)))
    return Result("portfolio", "", eq, dates, [1.0] * len(eq), 0.0, [], 365)


def main():
    out = {}
    for name, spec in PORTFOLIOS.items():
        r = combine(spec)
        s = r.summary()
        out[name] = {**s, "equity": r.equity[::5], "dates": r.dates[::5]}
        print(f"{name:40s} CAGR {s['cagr']:+.1%}  Sharpe {s['sharpe']:.2f}  MaxDD {s['max_dd']:.0%}  "
              f"vol {s['vol']:.0%}  {s['start']}→{s['end']}")
    Path("docs/research").mkdir(parents=True, exist_ok=True)
    Path("docs/research/portfolio.json").write_text(json.dumps(out, default=float), encoding="utf-8")


if __name__ == "__main__":
    main()
