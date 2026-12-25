"""Backtest the SPY RSI(2) swing the way the live bot trades it (tradebot/spyswing.py).

    python -m tradebot.research.rsi2_swing data/SPY_5m.json.gz

Uses the live rule functions (setups/spy_swing.py) and the live risk settings (RiskConfig.spyswing),
so the two can't drift apart. Execution model:
- decide once a day at the close of the 15:50 bar (12:50 on 1pm-close days) and fill at that price
- the safety stop is checked on every closed 5-minute bar. The live bot has no resting stop order: it
  sells at market after the bar closes, so a stop fills at the NEXT bar's open (the next morning if
  the last bar of the day hit it). stop_fill="stop" gives the optimistic version, for comparison.
- $0.01 a share slippage each way, no commission, whole shares
Bars may be dividend-adjusted (the downloader's default). Every signal compares prices with other
prices, so a common adjustment factor cancels out; P&L then includes dividends, the live journal's doesn't.
Train = before 2024, holdout = 2024 on.
"""
from __future__ import annotations

import argparse
import math
import statistics as st
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date

from ..config import RiskConfig
from ..market_hours import shift_for_early_close
from ..models import Bar
from ..setups.spy_day import et_date, to_et_hm
from ..setups.spy_swing import SwingParams, entry_idea, exit_reason
from ..spyswing import DECIDE_FROM
from .daytrade import load, session_only

SLIP = 0.01
CUT = date(2024, 1, 1)


@dataclass
class SwingTrade:
    day: date
    exit_day: date
    entry: float
    exit: float
    qty: int
    r: float
    pnl: float
    why: str


class Days:
    """Session bars grouped by day, plus each day's decision bar and high/low/close."""

    def __init__(self, bars: list[Bar]):
        by_day: dict[date, list[Bar]] = defaultdict(list)
        for b in session_only(bars):
            by_day[et_date(b.ts)].append(b)
        self.days = sorted(by_day)
        self.bars = [by_day[d] for d in self.days]
        self.decide = []          # index of the decision bar in that day's bars, or None if missing
        for d, day_bars in zip(self.days, self.bars):
            hm = shift_for_early_close(DECIDE_FROM, d)
            self.decide.append(next((k for k, b in enumerate(day_bars) if to_et_hm(b.ts) == hm), None))
        self.close = [x[-1].close for x in self.bars]
        self.high = [max(b.high for b in x) for x in self.bars]
        self.low = [min(b.low for b in x) for x in self.bars]

    def next_open(self, i: int, k: int) -> float | None:
        """Open of the bar after bar k of day i."""
        if k + 1 < len(self.bars[i]):
            return self.bars[i][k + 1].open
        return self.bars[i + 1][0].open if i + 1 < len(self.days) else None


def size(entry: float, stop: float, cfg: RiskConfig) -> int:
    """Same as RiskManager.size: risk to the stop, capped by position dollars, whole shares."""
    return math.floor(min(cfg.risk_dollars / (entry - stop), cfg.max_position_dollars / entry))


def run(data: Days, p: SwingParams = SwingParams(), cfg: RiskConfig | None = None,
        stop_fill: str = "next_open") -> list[SwingTrade]:
    cfg = cfg or RiskConfig.spyswing()
    out: list[SwingTrade] = []
    pos = None                    # (day index, entry, stop, qty)
    n = max(p.trend_days, p.atr_days + 1)
    for i, d in enumerate(data.days):
        stopped = False
        k0 = data.decide[i]
        for k, b in enumerate(data.bars[i]):
            if pos and b.low <= pos[2] and (i > pos[0] or k > k0):
                px = min(pos[2], b.open) if stop_fill == "stop" else data.next_open(i, k)
                if px is None:
                    return out    # data ends before the fill
                out.append(_close(data, pos, i, px, "stop"))
                pos, stopped = None, True
            if k != k0 or i < n or stopped:   # after a losing stop the live risk gate is done for the day
                continue
            lo = i - n
            hist_c = data.close[lo:i]
            if pos:
                why = exit_reason(hist_c, b.close, i - pos[0], p)
                if why:
                    out.append(_close(data, pos, i, b.close, "max hold" if why.startswith("held") else "5-day avg"))
                    pos = None
                continue
            idea = entry_idea(hist_c, data.high[lo:i], data.low[lo:i], b.close, p)
            if idea and idea.passed:
                qty = size(idea.entry, idea.stop, cfg)
                if qty > 0:
                    pos = (i, idea.entry, idea.stop, qty)
    return out


def _close(data: Days, pos, i: int, px: float, why: str) -> SwingTrade:
    i0, entry, stop, qty = pos
    per = px - entry - 2 * SLIP
    return SwingTrade(data.days[i0], data.days[i], entry, px, qty, per / (entry - stop), per * qty, why)


def fmt(trades: list[SwingTrade]) -> str:
    if not trades:
        return "  0 trades"
    pnl = [t.pnl for t in trades]
    eq = peak = dd = 0.0
    for x in pnl:
        eq += x
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return (f"{len(trades):3d} trades win {sum(x > 0 for x in pnl) / len(pnl):4.0%} avg {st.mean(t.r for t in trades):+.2f}R "
            f"${st.mean(pnl):+5.0f}/trade total ${sum(pnl):+7,.0f} maxDD ${dd:+7,.0f}")


def main(argv=None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("bars")
    a = ap.parse_args(argv)
    data = Days(load(a.bars))
    print(f"{len(data.days)} days {data.days[0]} .. {data.days[-1]}; holdout from {CUT}")
    runs = [("LIVE SETTINGS", SwingParams(), "next_open"), ("  same, stop filled at its price", SwingParams(), "stop")]
    runs += [(f"  stop {s:g} ATR, max {m} days", SwingParams(stop_atr=s, max_hold_days=m), "next_open")
             for s in (2.5, 3.0, 4.0) for m in (5, 10) if (s, m) != (4.0, 10)]
    for name, p, fill in runs:
        t = run(data, p, stop_fill=fill)
        print(f"{name:32s} | train {fmt([x for x in t if x.day < CUT])} | holdout {fmt([x for x in t if x.day >= CUT])}")
        if name == "LIVE SETTINGS" and t:
            print(f"{'':32s}   exits {dict(Counter(x.why for x in t))}, biggest position ${max(x.qty * x.entry for x in t):,.0f}")


if __name__ == "__main__":
    main()
