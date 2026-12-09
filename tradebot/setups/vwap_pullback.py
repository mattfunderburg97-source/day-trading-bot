from __future__ import annotations

from typing import Sequence

from ..indicators import ema, et_date, utc_date, vwap
from ..models import AssetClass, Bar, Signal

SETUP = "B: VWAP pullback"


def vwap_pullback(
    bars: Sequence[Bar],
    symbol: str,
    asset_class: AssetClass,
    trend_bars: int = 6,
    touch_tol: float = 0.001,
) -> tuple[Signal | None, str]:
    """Setup B on 5-minute bars. Stocks anchor VWAP to the ET day, crypto to the UTC day."""
    key = et_date if asset_class is AssetClass.STOCK else utc_date
    need = max(21, trend_bars + 3)
    if len(bars) < need:
        return None, f"need {need} bars, have {len(bars)}"
    closes = [b.close for b in bars]
    vw = vwap(bars, key)
    e20 = ema(closes, 20)
    last = bars[-1]
    n = len(bars)

    # Context: the 30 minutes before the pullback held above VWAP and the 20 EMA, making higher highs.
    win = range(n - 2 - trend_bars, n - 2)
    if any(e20[i] is None or bars[i].close <= vw[i] or bars[i].close <= e20[i] for i in win):
        return None, "no clean trend above VWAP and 20 EMA for 30 min"
    first_half = [bars[i].high for i in win][: trend_bars // 2]
    second_half = [bars[i].high for i in win][trend_bars // 2 :]
    if max(second_half) <= max(first_half):
        return None, "no higher highs"

    # Pullback: one of the last two bars touched VWAP or the 20 EMA; last bar closes green back above both.
    touched = any(
        bars[i].low <= max(vw[i], e20[i]) * (1 + touch_tol) for i in (n - 2, n - 1)
    )
    if not touched:
        return None, "no pullback to VWAP / 20 EMA"
    if not (last.green and last.close > vw[-1] and last.close > e20[-1]):
        return None, "no green 5-min close back above VWAP and 20 EMA"

    # Skip third-or-later pullback of the session.
    day = key(last.ts)
    touches, above = 0, False
    for i, b in enumerate(bars):
        if key(b.ts) != day:
            continue
        is_touch = b.low <= vw[i] * (1 + touch_tol)
        if is_touch and above:
            touches += 1
        above = not is_touch
    if touches >= 3:
        return None, f"pullback #{touches} to VWAP today (3rd+ is a skip)"

    today = [b for b in bars if key(b.ts) == day]
    avg_vol = sum(b.volume for b in today) / len(today)
    if last.volume < 0.5 * avg_vol:
        return None, "volume drying up"

    entry = last.close
    stop = min(b.low for b in bars[-3:])
    if stop >= entry:
        return None, "stop not below entry"
    r = entry - stop
    hod = max(b.high for b in today[:-1]) if len(today) > 1 else entry
    nd = 2 if asset_class is AssetClass.STOCK else 6
    return (
        Signal(
            symbol=symbol,
            asset_class=asset_class,
            setup=SETUP,
            entry=round(entry, nd),
            stop=round(stop, nd),
            target2=round(max(hod, entry + 2 * r), nd),
            ts=last.ts,
            reason=f"trend above VWAP {vw[-1]:.2f}/EMA20 {e20[-1]:.2f}, pullback held, green close {entry:.2f}",
        ),
        "signal",
    )
