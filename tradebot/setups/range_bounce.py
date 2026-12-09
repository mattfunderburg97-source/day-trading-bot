from __future__ import annotations

from typing import Sequence

from ..indicators import resample
from ..models import AssetClass, Bar, Signal

SETUP = "C: Range bounce"


def range_support_bounce(
    h1: Sequence[Bar],
    m15: Sequence[Bar],
    symbol: str,
    lookback_hours: int = 72,
    zone_pct: float = 0.004,
    stop_pct: float = 0.0075,
) -> tuple[Signal | None, str]:
    """Setup C (crypto): bounce off a 3-day support zone, 15-minute trigger."""
    if len(h1) < lookback_hours or len(m15) < 2:
        return None, f"need {lookback_hours} hourly bars and 2 fifteen-minute bars"
    window = list(h1[-lookback_hours:])
    hist = window[:-2]  # tests before the current one
    support = min(b.low for b in hist)
    zone_top = support * (1 + zone_pct)
    range_top = max(b.high for b in window)

    # Count distinct prior tests of the zone (touches at least 3 hours apart).
    tests, last_i = 0, -10
    for i, b in enumerate(hist):
        if b.low <= zone_top:
            if i - last_i >= 3:
                tests += 1
            last_i = i
    if tests < 2:
        return None, f"support {support:.2f} tested {tests}x (need 2+)"
    if tests >= 4:
        return None, f"support tested {tests}x already (likely to break)"

    h4 = resample(window, 240)
    if len(h4) < 7:
        return None, "not enough 4h history"
    if h4[-1].close < h4[-7].close * 0.99:
        return None, "4h trend is down"

    a, b = m15[-2], m15[-1]
    if min(a.low, b.low) > zone_top:
        return None, f"price has not tagged support zone {support:.2f}-{zone_top:.2f}"
    if b.close <= zone_top:
        return None, "no 15-min close back above support"

    entry = b.close
    stop = support * (1 - stop_pct)
    r = entry - stop
    if range_top < entry + 2 * r:
        return None, "range top is closer than 2R"
    return (
        Signal(
            symbol=symbol,
            asset_class=AssetClass.CRYPTO,
            setup=SETUP,
            entry=round(entry, 6),
            stop=round(stop, 6),
            target2=round(range_top, 6),
            ts=b.ts,
            reason=f"support {support:.2f} tested {tests}x, 4h flat/up, 15m close {entry:.2f} back above zone",
            time_stop_hours=8,
        ),
        "signal",
    )
