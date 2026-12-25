"""Backtest the SPY day trader (tradebot/setups/spy_day.py) on 5-minute bars.

    python -m tradebot.research.daytrade SPY_5m.json [--daily SPY_1d.json]

Bars: a JSON list of [epoch_seconds_utc_bar_open, open, high, low, close, volume], regular
session only. Daily closes come from --daily (same format) or from the 5-min bars themselves.

Execution model (conservative):
- enter at the signal bar's close plus 1 cent slippage; exits pay 1 cent too
- stop and target touched in the same bar -> the stop wins
- time stop: out at the close of the first bar at/after N minutes in the trade
- everything flat at 15:55 ET (12:55 on 1pm-close days); one position at a time
- daily rules: at most `max_trades` trades, stop for the day at +day_goal_r / -day_loss_r
Results are in R (multiples of the risk per trade); $ = R x risk_dollars.
"""
from __future__ import annotations

import argparse
import itertools
import json
from collections import defaultdict
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from functools import lru_cache

from ..market_hours import shift_for_early_close
from ..models import Bar
from ..setups.spy_day import LONG, DayIdea, DayParams, build_context, et_date, scan, to_et_hm

SLIP = 0.01


def load(path: str) -> list[Bar]:
    import gzip
    rows = json.load(gzip.open(path, "rt") if path.endswith(".gz") else open(path))
    return [Bar(datetime.fromtimestamp(r[0], timezone.utc), *map(float, r[1:6])) for r in rows]


def session_only(bars: list[Bar]) -> list[Bar]:
    """Regular-session bars only. SIP data has after-hours bars past 1pm on early-close days: drop them."""
    return [b for b in bars if "09:30" <= to_et_hm(b.ts) < _session_end(et_date(b.ts), "16:00")]


# "HH:MM" for that day, 3 hours earlier on 1pm closes, like the live risk gate
_session_end = lru_cache(maxsize=None)(lambda day, hm: shift_for_early_close(hm, day))


def daily_from(bars: list[Bar]) -> list[tuple]:
    last = {}
    for b in bars:
        last[et_date(b.ts)] = b.close
    return sorted(last.items())


def find_ideas(bars: list[Bar], daily: list[tuple], p: DayParams, letters: str = "ABC") -> dict[int, list[DayIdea]]:
    """bar index -> ideas that PASSED every check at that bar's close."""
    out: dict[int, list[DayIdea]] = {}
    di = 0
    closes: list[float] = []
    cur_day = None
    for i in range(30, len(bars)):
        d = et_date(bars[i].ts)
        if d != cur_day:
            cur_day = d
            while di < len(daily) and daily[di][0] < d:
                closes.append(daily[di][1])
                di += 1
        ctx = build_context(bars[max(0, i - 199): i + 1], closes)
        if ctx is None:
            continue
        ok = [x for x in scan(ctx, p, letters) if x.passed]
        if ok:
            out[i] = ok
    return out


@dataclass(frozen=True)
class Exits:
    target_r: float = 2.0
    time_stop_min: int | None = None
    max_trades: int = 3
    day_goal_r: float = 2.0
    day_loss_r: float = 2.0
    breakeven_at_r: float | None = None


@dataclass
class Trade:
    day: object
    setup: str
    side: str
    r: float
    minutes: int
    exit: str
    entry_hm: str


def simulate(bars: list[Bar], ideas: dict[int, list[DayIdea]], ex: Exits) -> list[Trade]:
    trades: list[Trade] = []
    i, n = 0, len(bars)
    day_r: dict = defaultdict(float)
    day_n: dict = defaultdict(int)
    while i < n:
        if i not in ideas:
            i += 1
            continue
        b = bars[i]
        d = et_date(b.ts)
        if day_n[d] >= ex.max_trades or day_r[d] >= ex.day_goal_r or day_r[d] <= -ex.day_loss_r \
                or to_et_hm(b.ts) >= _session_end(d, "15:30"):
            i += 1
            continue
        idea = ideas[i][0]
        sgn = 1 if idea.side == LONG else -1
        entry = idea.entry + sgn * SLIP
        risk = abs(entry - idea.stop)
        if risk <= 0:
            i += 1
            continue
        stop, target = idea.stop, entry + sgn * ex.target_r * risk
        j, why, px = i + 1, "eod", None
        while j < n and et_date(bars[j].ts) == d:
            x = bars[j]
            mins = int((x.ts - b.ts).total_seconds() // 60)
            hit_stop = (x.low <= stop) if sgn > 0 else (x.high >= stop)
            hit_tgt = (x.high >= target) if sgn > 0 else (x.low <= target)
            if hit_stop:
                why, px = ("breakeven" if stop == entry else "stop"), stop
                break
            if hit_tgt:
                why, px = "target", target
                break
            if ex.breakeven_at_r is not None and sgn * (x.close - entry) >= ex.breakeven_at_r * risk:
                stop = entry
            if ex.time_stop_min is not None and mins >= ex.time_stop_min:
                why, px = "time", x.close
                break
            if to_et_hm(x.ts) >= _session_end(d, "15:50"):
                why, px = "eod", x.close
                break
            j += 1
        if px is None:
            j = min(j, n - 1)
            px = bars[j].close
        r = (sgn * (px - entry) - SLIP) / risk
        trades.append(Trade(d, idea.setup, idea.side, r, int((bars[min(j, n - 1)].ts - b.ts).total_seconds() // 60),
                            why, to_et_hm(b.ts)))
        day_r[d] += r
        day_n[d] += 1
        i = j + 1
    return trades


def stats(trades: list[Trade]) -> dict:
    if not trades:
        return {"n": 0, "win": 0.0, "avg_r": 0.0, "total_r": 0.0, "max_dd_r": 0.0, "pf": 0.0}
    rs = [t.r for t in trades]
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    gains = sum(r for r in rs if r > 0)
    losses = -sum(r for r in rs if r < 0)
    return {"n": len(rs), "win": sum(r > 0 for r in rs) / len(rs), "avg_r": sum(rs) / len(rs),
            "total_r": sum(rs), "max_dd_r": dd, "pf": gains / losses if losses else float("inf")}


def fmt(s: dict) -> str:
    return (f"{s['n']:4d} trades  win {s['win']:5.1%}  avg {s['avg_r']:+.2f}R  total {s['total_r']:+6.1f}R"
            f"  maxDD {s['max_dd_r']:+5.1f}R  PF {s['pf']:.2f}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("bars")
    ap.add_argument("--daily")
    ap.add_argument("--holdout", type=float, default=0.33, help="last fraction of days kept for the final check")
    ap.add_argument("--risk", type=float, default=250.0)
    a = ap.parse_args(argv)
    bars = session_only(load(a.bars))
    daily = sorted((et_date(b.ts), b.close) for b in load(a.daily)) if a.daily else daily_from(bars)
    days = sorted({et_date(b.ts) for b in bars})
    cut = days[int(len(days) * (1 - a.holdout))]
    print(f"{len(bars)} bars, {len(days)} days {days[0]} .. {days[-1]}; holdout from {cut}")

    variants = {
        "full rules": DayParams(),
        "no candle check": DayParams(use_candles=False),
        "no daily trend filter": DayParams(use_daily_regime=False),
        "longs only": DayParams(sides="B"),
        "shorts only": DayParams(sides="S"),
    }
    grid = [Exits(target_r=t, time_stop_min=m) for t, m in itertools.product((1.0, 1.5, 2.0, 3.0), (30, 60, 120, None))]
    base_ex = Exits(target_r=2.0, time_stop_min=None)
    for name, p in variants.items():
        ideas = find_ideas(bars, daily, p)
        tr = simulate(bars, ideas, base_ex)
        print(f"\n== {name} (2R target, hold to EOD) ==  {fmt(stats(tr))}")
        if name != "full rules":
            continue
        print("by setup/side:")
        groups = defaultdict(list)
        for t in tr:
            groups[(t.setup, t.side)].append(t)
        for k in sorted(groups):
            print(f"  {k[0]:20s} {'long ' if k[1] == LONG else 'short'} {fmt(stats(groups[k]))}")
        print("\nexit grid (train | holdout):")
        rows = []
        for ex in grid:
            t_all = simulate(bars, ideas, ex)
            tr_ = [t for t in t_all if t.day < cut]
            ho = [t for t in t_all if t.day >= cut]
            rows.append((ex, stats(tr_), stats(ho), stats(t_all)))
        for ex, s1, s2, s3 in rows:
            tm = f"{ex.time_stop_min}m" if ex.time_stop_min else "EOD"
            print(f"  target {ex.target_r:.1f}R time {tm:>4s} | {fmt(s1)} | {fmt(s2)}")
        best = max(rows, key=lambda r: r[1]["total_r"])
        ex, s1, s2, s3 = best
        print(f"\nbest on train: target {ex.target_r}R, time {ex.time_stop_min or 'EOD'}")
        print(f"  train   {fmt(s1)}\n  holdout {fmt(s2)}\n  all     {fmt(s3)}  = ${s3['total_r'] * a.risk:+,.0f} at ${a.risk:.0f}/trade")
        be = simulate(bars, ideas, replace(ex, breakeven_at_r=1.0))
        print(f"  same + stop to breakeven at 1R: {fmt(stats(be))}")
        lim = simulate(bars, ideas, replace(ex, max_trades=99, day_goal_r=99, day_loss_r=99))
        print(f"  same without the daily limits:  {fmt(stats(lim))}")


if __name__ == "__main__":
    main()
