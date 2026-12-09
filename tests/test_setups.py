from datetime import datetime, timedelta, timezone

from helpers import TUE_0930_ET, bar, et
from tradebot.indicators import ema
from tradebot.models import AssetClass
from tradebot.setups import opening_range_breakout, range_support_bounce, vwap_pullback

UTC = timezone.utc


# --- Setup A: ORB --------------------------------------------------------------
def orb_bars(breakout_close=104.5, gap_open=103.0, prev_close=100.0, or_low=102.5):
    prev = [bar(et(15, 55, day=7), prev_close, prev_close, prev_close, prev_close, 5000)]
    t = TUE_0930_ET
    m = timedelta(minutes=5)
    today = [
        bar(t, gap_open, 103.6, or_low, 103.4, 3000),
        bar(t + m, 103.4, 104.0, 103.0, 103.8, 2500),
        bar(t + 2 * m, 103.8, 103.9, 103.2, 103.5, 2000),
        bar(t + 3 * m, 103.5, 103.95, 103.3, 103.8, 1500),  # 9:45 bar stays inside
        bar(t + 4 * m, 103.8, breakout_close + 0.2, 103.9, breakout_close, 6000),  # 9:50 breakout
    ]
    return prev + today


def test_orb_fires_on_first_close_above_range():
    sig, why = opening_range_breakout(orb_bars(), "XYZ")
    assert sig, why
    assert sig.entry == 104.5 and sig.stop == 103.9  # breakout candle low is tighter than OR midpoint
    assert sig.target2 == round(104.5 + 3 * 0.6, 2)
    assert sig.exit_by_et == "11:30"


def test_orb_skips_small_gap():
    sig, why = opening_range_breakout(orb_bars(gap_open=101.0), "XYZ")
    assert sig is None and "gap" in why


def test_orb_skips_wide_range():
    sig, why = opening_range_breakout(orb_bars(or_low=99.0), "XYZ")
    assert sig is None and "wider" in why


def test_orb_skips_no_breakout():
    sig, why = opening_range_breakout(orb_bars(breakout_close=103.9), "XYZ")
    assert sig is None


def test_orb_waits_for_9_45():
    sig, why = opening_range_breakout(orb_bars()[:3], "XYZ")
    assert sig is None and "not complete" in why
    sig, why = opening_range_breakout(orb_bars()[:4], "XYZ")
    assert sig is None and "before 9:45" in why


# --- Setup B: VWAP pullback ---------------------------------------------------
def trend_then_pullback(pull_to_ema=True):
    start = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)
    m = timedelta(minutes=5)
    bars = []
    for i in range(30):
        p = 100 + i * 0.3
        bars.append(bar(start + i * m, p - 0.1, p + 0.3, p - 0.2, p + 0.1, 100))
    last_close = bars[-1].close
    # pullback bar: close a bit lower; low reaches the 20 EMA
    pb_close = last_close - 0.8
    e = ema([b.close for b in bars] + [pb_close], 20)[-1]
    low = e * 0.9995 if pull_to_ema else e + 1.0
    bars.append(bar(start + 30 * m, last_close, last_close + 0.05, low, pb_close, 100))
    # confirmation: green close back up
    bars.append(bar(start + 31 * m, pb_close, pb_close + 0.9, pb_close - 0.1, pb_close + 0.8, 120))
    return bars


def test_vwap_pullback_fires():
    sig, why = vwap_pullback(trend_then_pullback(), "ETH-USD", AssetClass.CRYPTO)
    assert sig, why
    assert sig.stop < sig.entry
    assert sig.stop == round(min(b.low for b in trend_then_pullback()[-3:]), 6)


def test_vwap_pullback_needs_a_pullback():
    sig, why = vwap_pullback(trend_then_pullback(pull_to_ema=False), "ETH-USD", AssetClass.CRYPTO)
    assert sig is None and "pullback" in why


def test_vwap_pullback_needs_trend():
    start = datetime(2026, 12, 8, 1, 0, tzinfo=UTC)
    bars = [bar(start + timedelta(minutes=5 * i), 100, 100.5, 99.5, 100 + (0.2 if i % 2 else -0.2), 100) for i in range(40)]
    sig, why = vwap_pullback(bars, "ETH-USD", AssetClass.CRYPTO)
    assert sig is None


# --- Setup C: range bounce ----------------------------------------------------
def range_data(tests_at=(15, 45), tag=True, top=110.0, trend_down=False):
    start = datetime(2026, 12, 5, 0, 0, tzinfo=UTC)
    h1 = []
    for i in range(80):
        c = 105.0 - (i * 0.15 if trend_down else 0)
        lo = 104.0 if not trend_down else c - 1
        hi = min(c + 1, top)
        if i in tests_at:
            lo = 100.0 if i == tests_at[0] else 100.2
        if i == 30:
            hi = top
        h1.append(bar(start + timedelta(hours=i), c, hi, lo, c, 1000))
    t = start + timedelta(hours=80)
    lo15 = 100.3 if tag else 101.5
    m15 = [bar(t, 100.6, 100.7, lo15, 100.5, 50), bar(t + timedelta(minutes=15), 100.5, 100.9, 100.35 if tag else 101.6, 100.8, 60)]
    return h1, m15


def test_range_bounce_fires():
    h1, m15 = range_data()
    sig, why = range_support_bounce(h1, m15, "SOL-USD")
    assert sig, why
    assert sig.entry == 100.8 and sig.stop == 99.25 and sig.target2 == 110.0
    assert sig.time_stop_hours == 8


def test_range_bounce_needs_two_prior_tests():
    h1, m15 = range_data(tests_at=(15,))
    assert range_support_bounce(h1, m15, "SOL-USD")[0] is None


def test_range_bounce_skips_overtested_support():
    h1, m15 = range_data(tests_at=(15, 25, 45, 60))
    sig, why = range_support_bounce(h1, m15, "SOL-USD")
    assert sig is None and "likely to break" in why


def test_range_bounce_needs_room_for_2r():
    h1, m15 = range_data(top=103.0)
    sig, why = range_support_bounce(h1, m15, "SOL-USD")
    assert sig is None and "2R" in why


def test_range_bounce_needs_tag():
    h1, m15 = range_data(tag=False)
    assert range_support_bounce(h1, m15, "SOL-USD")[0] is None
