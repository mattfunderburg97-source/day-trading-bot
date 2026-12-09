from __future__ import annotations

from datetime import timedelta
from typing import Sequence

from ..indicators import et_date, to_et_hm, vwap
from ..models import AssetClass, Bar, Signal

SETUP = "A: ORB"


def _interval(bars: Sequence[Bar]) -> timedelta:
    return bars[-1].ts - bars[-2].ts if len(bars) > 1 else timedelta(minutes=5)


def opening_range_breakout(
    bars: Sequence[Bar],
    symbol: str,
    prev_close: float | None = None,
    spy_bars: Sequence[Bar] | None = None,
    min_gap: float = 0.02,
    max_range_pct: float = 0.03,
) -> tuple[Signal | None, str]:
    """Setup A on 5-minute bars (regular session, ET)."""
    if len(bars) < 2:
        return None, "not enough bars"
    last = bars[-1]
    day = et_date(last.ts)
    step = _interval(bars)
    session = [b for b in bars if et_date(b.ts) == day and "09:30" <= to_et_hm(b.ts) < "16:00"]
    opening = [b for b in session if to_et_hm(b.ts) < "09:45"]
    if not opening or to_et_hm(opening[-1].ts + step) < "09:45":
        return None, "opening range (9:30-9:45 ET) not complete"
    if to_et_hm(last.ts) < "09:45":
        return None, "no trades before 9:45 ET"
    if to_et_hm(last.ts + step) > "11:30":
        return None, "ORB window closed (11:30 ET)"

    if prev_close is None:
        earlier = [b for b in bars if et_date(b.ts) < day and to_et_hm(b.ts) < "16:00"]
        prev_close = earlier[-1].close if earlier else None
    if prev_close is None:
        return None, "no previous close to measure the gap"
    gap = session[0].open / prev_close - 1
    if gap < min_gap:
        return None, f"gap {gap:.1%} below {min_gap:.0%}"

    hi = max(b.high for b in opening)
    lo = min(b.low for b in opening)
    if (hi - lo) / hi > max_range_pct:
        return None, f"opening range {(hi - lo) / hi:.1%} wider than {max_range_pct:.0%}"

    after = [b for b in session if to_et_hm(b.ts) >= "09:45"]
    if last.close <= hi:
        return None, "no 5-min close above the opening range high"
    if any(b.close > hi for b in after[:-1]):
        return None, "breakout already happened earlier (not the first close above)"
    prior = session[:-1]
    if last.volume <= sum(b.volume for b in prior) / len(prior):
        return None, "breakout candle volume not above prior candles"

    if spy_bars:
        spy_v = vwap(spy_bars)
        if len(spy_bars) >= 4 and spy_bars[-1].close < spy_v[-1] and spy_bars[-1].close < spy_bars[-4].close:
            return None, "SPY falling through its VWAP"

    entry = last.close
    stop = max((hi + lo) / 2, last.low)
    stop = min(stop, entry * 0.995)  # at least 0.5% away
    r = entry - stop
    return (
        Signal(
            symbol=symbol,
            asset_class=AssetClass.STOCK,
            setup=SETUP,
            entry=round(entry, 2),
            stop=round(stop, 2),
            target2=round(entry + 3 * r, 2),
            ts=last.ts,
            reason=f"gap {gap:.1%}, OR {lo:.2f}-{hi:.2f}, close {entry:.2f} above OR high on volume",
            exit_by_et="11:30",
        ),
        "signal",
    )
