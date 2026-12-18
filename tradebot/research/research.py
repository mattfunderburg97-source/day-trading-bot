"""Strategy research: parameter search in-sample, honest evaluation out-of-sample.

    python -m tradebot.research.research   # uses data/history/*.csv, writes docs/research/results.json + .md

Method
1. Split each symbol's history: first 60% = in-sample (IS), last 40% = out-of-sample (OOS).
2. For each strategy family, try a small grid of parameters on IS only. Pick the best by IS Sharpe.
3. Report that pick on OOS, next to buy-and-hold and the MEDIAN OOS result across the whole grid.
   A family whose median is good is robust; one whose only good number is the IS-picked one is curve-fit.
4. Re-run the OOS pick at 2x costs to see if the edge survives worse fills.
"""
from __future__ import annotations

import itertools
import json
import statistics
from pathlib import Path

HISTORY_DIR = Path(__file__).resolve().parents[2] / "data" / "history"

from .backtest import Bars, load_bars, run
from .signals import SIGNALS, vol_target

COSTS = {True: 0.004, False: 0.0005}   # per side: crypto 0.40% (fee+slippage), stocks 0.05%
SPLIT = 0.6

GRIDS = {
    "buy_hold": [{}],
    "trend_sma": [{"n": n} for n in (20, 50, 100, 150, 200)],
    "sma_cross": [{"fast": f, "slow": s} for f, s in itertools.product((10, 20, 50), (50, 100, 200)) if f < s],
    "donchian": [{"entry": e, "exit": x} for e, x in itertools.product((20, 55, 100), (10, 20, 50)) if x < e],
    "tsmom": [{"lookbacks": lb} for lb in ((21, 63, 126, 252), (63, 126, 252), (21, 63), (126,), (252,))],
    "rsi2_reversion": [{"entry": e, "trend_n": t} for e, t in itertools.product((5, 10, 20), (100, 200))],
    "ema_trend_volnorm": [{"fast": f, "slow": s} for f, s in ((10, 50), (20, 100), (30, 150))],
}


def evaluate(bars: Bars, family: str, params: dict, start: int, end: int, cost_mult=1.0, vt: float | None = None):
    w = SIGNALS[family](bars.close, **params)          # computed on full history (causal) for warm-up
    if vt:
        w = vol_target(w, bars.close, target=vt, periods_per_year=bars.periods_per_year)
    sub = bars.slice(start, end)
    name = family + (" " + json.dumps(params) if params else "") + (f" vt{vt:.0%}" if vt else "")
    return run(sub, w[start:end], name, COSTS[bars.continuous] * cost_mult)


def study(bars: Bars) -> dict:
    n = len(bars.close)
    split = int(n * SPLIT)
    # Leave 260 bars of warm-up so long indicators exist at the start of IS.
    is_rng, oos_rng = (260, split), (split, n)
    out = {"symbol": bars.symbol, "is_period": [bars.dates[is_rng[0]], bars.dates[split - 1]],
           "oos_period": [bars.dates[split], bars.dates[-1]], "families": []}
    for fam, grid in GRIDS.items():
        is_res = [(p, evaluate(bars, fam, p, *is_rng)) for p in grid]
        best_p, best_is = max(is_res, key=lambda x: x[1].sharpe)
        oos = evaluate(bars, fam, best_p, *oos_rng)
        oos_all = [evaluate(bars, fam, p, *oos_rng).sharpe for p in grid]
        oos_2x = evaluate(bars, fam, best_p, *oos_rng, cost_mult=2)
        vt_target = 0.40 if bars.continuous else 0.12
        oos_vt = evaluate(bars, fam, best_p, *oos_rng, vt=vt_target)
        full = evaluate(bars, fam, best_p, 260, n)
        out["families"].append({
            "family": fam, "params": best_p,
            "is": best_is.summary(), "oos": oos.summary(), "oos_2x_costs": oos_2x.summary(),
            "oos_voltarget": oos_vt.summary(), "full": full.summary(),
            "oos_sharpe_median_all_params": statistics.median(oos_all),
            "oos_sharpe_range_all_params": [min(oos_all), max(oos_all)],
            "oos_equity": oos.equity[:: max(1, len(oos.equity) // 300)],
        })
    return out


def fmt_table(studies: list[dict]) -> str:
    lines = []
    for s in studies:
        bh = next(f for f in s["families"] if f["family"] == "buy_hold")["oos"]
        lines.append(f"\n### {s['symbol']}  (tuned {s['is_period'][0]}→{s['is_period'][1]}, "
                     f"tested {s['oos_period'][0]}→{s['oos_period'][1]})\n")
        lines.append("| Strategy (params picked in-sample) | OOS CAGR | OOS Sharpe | OOS Max DD | Trades | Win % | "
                     "Median OOS Sharpe, all params | OOS Sharpe @2x costs | OOS Sharpe vol-targeted |")
        lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|")
        for f in sorted(s["families"], key=lambda f: -f["oos"]["sharpe"]):
            o = f["oos"]
            mark = " ✅" if o["sharpe"] > bh["sharpe"] and o["max_dd"] < bh["max_dd"] else ""
            lines.append(f"| {f['family']} {json.dumps(f['params']) if f['params'] else ''}{mark} | {o['cagr']:+.1%} | "
                         f"{o['sharpe']:.2f} | {o['max_dd']:.0%} | {o['trades']} | {o['win_rate']:.0%} | "
                         f"{f['oos_sharpe_median_all_params']:.2f} | {f['oos_2x_costs']['sharpe']:.2f} | "
                         f"{f['oos_voltarget']['sharpe']:.2f} |")
    return "\n".join(lines)


def main(data_dir=None, out_dir="docs/research"):
    data_dir = data_dir or HISTORY_DIR
    studies = [study(load_bars(p)) for p in sorted(Path(data_dir).glob("*.csv"))]
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    (out / "results.json").write_text(json.dumps(studies, indent=1, default=float), encoding="utf-8")
    md = fmt_table(studies)
    (out / "results.md").write_text("# Out-of-sample strategy results\n" + md + "\n\n✅ = beat buy-and-hold on "
                                    "BOTH Sharpe and max drawdown out-of-sample.\n", encoding="utf-8")
    print(md)
    return studies


if __name__ == "__main__":
    main()
