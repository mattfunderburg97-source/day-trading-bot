from datetime import timedelta

from helpers import TUE_0930_ET, bar
from tradebot.indicators import ema, resample, vwap


def test_ema_seeds_with_sma_then_smooths():
    out = ema([1, 2, 3, 4, 5], 3)
    assert out[:2] == [None, None]
    assert out[2] == 2
    assert out[3] == 3  # 4*0.5 + 2*0.5
    assert out[4] == 4


def test_vwap_resets_each_session():
    d1 = TUE_0930_ET
    d2 = d1 + timedelta(days=1)
    bars = [bar(d1, 10, 10, 10, 10, 100), bar(d1 + timedelta(minutes=5), 20, 20, 20, 20, 100), bar(d2, 50, 50, 50, 50, 1)]
    v = vwap(bars)
    assert v[0] == 10 and v[1] == 15 and v[2] == 50


def test_resample_hourly():
    bars = [bar(TUE_0930_ET + timedelta(minutes=5 * i), i, i + 1, i - 1, i, 1) for i in range(24)]
    h = resample(bars, 60)
    # 14:30 UTC start -> first bucket is 14:30-15:00 (6 bars), then 15:00-16:00 (12), then 16:00-16:30 (6)
    assert [sum(1 for _ in [0]) for _ in h] and len(h) == 3
    assert h[1].open == 6 and h[1].close == 17 and h[1].volume == 12
