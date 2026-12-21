"""Setup K, breakout-retest: fires only after a breakout of a twice-tested ceiling, a pullback
to it and a confirmation candle; never on the breakout bar itself."""
from datetime import datetime, timedelta, timezone

from tradebot.models import AssetClass, Bar
from tradebot.setups.chart import CHART_STRATEGIES, breakout_retest

T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)


def _bars(path):
    """path: list of (open, high, low, close, volume)."""
    return [Bar(T0 + timedelta(hours=i), o, h, l, c, v) for i, (o, h, l, c, v) in enumerate(path)]


def _base():
    """100+ bars ranging 90-100 with three swing-high touches of the 100 ceiling."""
    out = []
    for i in range(130):
        ph = i % 20
        mid = 92 + (ph if ph < 10 else 20 - ph) * 0.75           # zig-zag 92 .. 99.5
        hi = 100.0 if ph == 10 and i > 20 else mid + 0.5
        out.append((mid - 0.2, hi, mid - 0.6, mid + 0.2, 100))
    return out


def _story(confirm=True, fail=False, breakout_vol=300):
    p = _base()
    p.append((99.0, 102.5, 98.8, 102.0, breakout_vol))           # breakout close above 100 on volume
    p.append((102.0, 103.5, 101.5, 103.0, 120))                  # follow-through
    p.append((103.0, 103.2, 101.0, 101.5, 90))                   # pulling back
    low = 95.0 if fail else 100.1
    close = 97.0 if fail else 100.6
    p.append((101.5, 101.6, low, close, 80))                     # retest of the old ceiling
    if confirm:
        p.append((100.7, 102.4, 100.5, 102.2, 110))              # green close above the prior high
    return _bars(p)


def test_fires_on_the_confirmation_bar_with_stop_under_the_retest():
    sig, why = breakout_retest(_story(), "TEST-USD", AssetClass.CRYPTO)
    assert sig is not None, why
    assert sig.setup == "K: Breakout retest" and sig.entry == 102.2
    assert sig.stop < 100.1                                     # below the retest low
    assert sig.target2 > 100 + 5                                # measured move above the ceiling
    assert (sig.target2 - sig.entry) / (sig.entry - sig.stop) >= 1.5


def test_never_buys_the_breakout_bar_itself():
    bars = _story()[:131]                                       # ends on the breakout candle
    assert breakout_retest(bars, "TEST-USD", AssetClass.CRYPTO)[0] is None


def test_waits_for_confirmation_and_rejects_failed_retests_and_weak_volume():
    assert breakout_retest(_story(confirm=False), "T", AssetClass.CRYPTO)[0] is None
    sig, why = breakout_retest(_story(fail=True), "T", AssetClass.CRYPTO)
    assert sig is None
    sig, why = breakout_retest(_story(breakout_vol=110), "T", AssetClass.CRYPTO)
    assert sig is None and "volume" in why


def test_fires_once_not_again_on_the_next_green_bar():
    bars = _story()
    nxt = Bar(bars[-1].ts + timedelta(hours=1), 102.2, 103.5, 102.0, 103.4, 100)
    assert breakout_retest(bars + [nxt], "T", AssetClass.CRYPTO)[0] is None


def test_registered_as_K():
    assert CHART_STRATEGIES["K"] is breakout_retest
