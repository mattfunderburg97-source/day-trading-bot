from datetime import datetime, timedelta, timezone

import pytest

from tradebot.brokers import PaperBroker
from tradebot.config import RiskConfig
from tradebot.gateway import OrderGateway
from tradebot.journal import Journal
from tradebot.models import AssetClass, Bar, Signal
from tradebot.risk import RiskManager
from tradebot.setups.chart import ceiling_target, pivots

UTC = timezone.utc
T0 = datetime(2026, 12, 1, tzinfo=UTC)


def series(closes, minutes=60):
    out = []
    for i, c in enumerate(closes):
        o = closes[i - 1] if i else c
        out.append(Bar(T0 + timedelta(minutes=minutes * i), o, max(o, c) * 1.001, min(o, c) * 0.999, c, 1000))
    return out


def channel(cycles=5):
    """Triangle wave between 100 and 110, ending on a dip to 100 and a green bar back to 101."""
    leg = list(range(100, 110)) + list(range(110, 100, -1))
    return [float(x) for x in leg * cycles] + [100.0, 101.0]


def test_pivots_find_each_swing_once():
    highs, lows = pivots(series(channel()))
    assert len(highs) == 5 and all(h == pytest.approx(110.11) for h in highs)
    assert len(lows) >= 4 and all(lo == pytest.approx(99.9) for lo in lows)


def test_ceiling_target_buys_the_floor_bounce_and_targets_the_average_ceiling():
    sig, why = ceiling_target(series(channel()), "ETH-USD", AssetClass.CRYPTO)
    assert sig, why
    assert sig.entry == 101.0
    assert sig.target2 == pytest.approx(110.11)
    assert sig.stop < 99.9
    assert "ceiling" in sig.reason


def test_ceiling_target_skips_mid_channel_and_without_bounce():
    bars = series(channel())
    assert ceiling_target(bars[:-1], "ETH-USD", AssetClass.CRYPTO)[0] is None      # still falling
    mid = series([float(x) for x in channel()[:-2]] + [104.0, 106.0])
    assert ceiling_target(mid, "ETH-USD", AssetClass.CRYPTO)[0] is None


def _gw(cfg):
    j = Journal(":memory:")
    return OrderGateway("coinbase", AssetClass.CRYPTO, PaperBroker("p", fee_rate=cfg.crypto_fee_rate), j, 3000.0,
                        RiskManager(cfg)), j


def test_stop_floor_keeps_the_ceiling_target():
    gw, j = _gw(RiskConfig.explore(crypto_fee_rate=0.0))
    d = gw.submit(Signal("SOL-USD", AssetClass.CRYPTO, "J: ceiling target", 100.0, 99.9, target2=103.0),
                  datetime(2026, 12, 9, 12, tzinfo=UTC))
    assert d.approved, d.reasons
    t = j.open_trades("coinbase")[0]
    assert t["stop"] == pytest.approx(99.4) and t["target2"] == pytest.approx(103.0)


def test_ceiling_hit_sells_everything():
    gw, j = _gw(RiskConfig.explore(crypto_fee_rate=0.0, stop_floor_pct=None, min_net_reward_risk={AssetClass.CRYPTO: 0.0}))
    t0 = datetime(2026, 12, 9, 12, tzinfo=UTC)
    gw.submit(Signal("SOL-USD", AssetClass.CRYPTO, "J: ceiling target", 100.0, 98.0, target2=103.0), t0)
    out = gw.on_bar("SOL-USD", Bar(t0, 100, 103.2, 100, 103, 1), t0 + timedelta(hours=1))
    assert any("final target" in o for o in out) and not j.open_trades("coinbase")


def test_profit_lock_banks_half_once_most_of_the_way_to_target():
    gw, j = _gw(RiskConfig.explore(crypto_fee_rate=0.0, stop_floor_pct=None, trailing_start_r=9.0))
    t0 = datetime(2026, 12, 9, 12, tzinfo=UTC)
    gw.submit(Signal("SOL-USD", AssetClass.CRYPTO, "M: manual", 100.0, 98.0, target2=108.0), t0)
    tid = j.open_trades("coinbase")[0]["id"]
    gw.on_bar("SOL-USD", Bar(t0, 100, 103.5, 100, 103, 1), t0 + timedelta(hours=1))   # 44% of the way: no lock
    assert j.get(tid)["stop"] == pytest.approx(98.0)
    gw.on_bar("SOL-USD", Bar(t0, 103, 106.5, 103, 106, 1), t0 + timedelta(hours=2))  # half off at 2R, then 81%: lock half
    assert j.get(tid)["stop"] == pytest.approx(104.0)


def test_marks_round_trip():
    j = Journal(":memory:")
    j.set_mark("coinbase", "BTC-USD", 100.5)
    j.set_mark("coinbase", "BTC-USD", 101.0)
    assert j.marks()[("coinbase", "BTC-USD")][0] == 101.0
