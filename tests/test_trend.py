"""Setup D: daily trend sleeves through the real gateway, risk check and journal."""
import dataclasses
from datetime import datetime, timedelta, timezone

import pytest

from tradebot.brokers import PaperBroker
from tradebot.brokers.base import BrokerSafetyError
from tradebot.config import TrendRiskConfig
from tradebot.gateway import OrderGateway
from tradebot.indicators import ET
from tradebot.journal import Journal
from tradebot.models import AssetClass, Bar, Signal
from tradebot.research.backtest import load_bars, run
from tradebot.research.signals import SIGNALS
from tradebot.risk import RiskManager, TrendRiskManager
from tradebot.trend import (HISTORY_DIR, SETUP, TrendRunner, TrendSleeve, decision_session,
                            target_weight)

UTC = timezone.utc
CRYPTO = AssetClass.CRYPTO
UP = [100.0 + i for i in range(150)]          # steady uptrend: trend_sma(100) says 1.0
DOWN = UP + [UP[-1] * 0.7] * 5                # breaks below the 100-day average


def runner(tmp_path, sleeves=None, cfg=None, equity=10_000.0, fee=0.0):
    risk = TrendRiskManager(cfg or TrendRiskConfig(crypto_fee_rate=fee))
    gw = OrderGateway("trend-crypto", CRYPTO, PaperBroker("p", fee_rate=fee), Journal(tmp_path / "j.db"),
                      equity, risk, who="trend runner")
    sleeves = sleeves or [TrendSleeve("BTC-USD", CRYPTO, "trend_sma", {"n": 100}, 0.5)]
    return TrendRunner(gw, sleeves)


NOW = datetime(2026, 12, 15, 0, 6, tzinfo=UTC)


def test_enters_with_disaster_stop_and_sleeve_sizing(tmp_path):
    r = runner(tmp_path)
    acts = r.decide("BTC-USD", UP, UP[-1], NOW, session="2026-12-14")
    t = r.open_trade("BTC-USD")
    assert "PASS" in acts[0] and t is not None
    assert t["setup"] == SETUP and t["target1"] is None and t["target2"] is None
    assert t["qty"] * UP[-1] == pytest.approx(5_000, rel=1e-4)     # 50% of $10k
    assert t["stop"] == pytest.approx(UP[-1] * 0.75)                # 25% crypto disaster stop
    assert r.last_session("BTC-USD") == "2026-12-14"


def test_holds_without_churn_then_exits_when_trend_breaks(tmp_path):
    r = runner(tmp_path)
    r.decide("BTC-USD", UP, UP[-1], NOW)
    assert r.decide("BTC-USD", UP + [UP[-1] * 1.01], UP[-1] * 1.01, NOW + timedelta(days=1)) == []
    acts = r.decide("BTC-USD", DOWN, DOWN[-1], NOW + timedelta(days=2))
    assert "trend off" in acts[0]
    closed = r.gw.journal.closed_trades("trend-crypto")
    assert len(closed) == 1 and closed[0]["pnl"] == pytest.approx((DOWN[-1] - UP[-1]) * closed[0]["qty"], abs=0.01)


def test_rebalances_only_beyond_band(tmp_path):
    noisy = [p * (1.03 if i % 2 else 0.97) for i, p in enumerate(UP)]   # ~50% annual vol, still uptrend
    vt = TrendSleeve("BTC-USD", CRYPTO, "trend_sma", {"n": 100}, 1.0, vol_target=0.25)
    r = runner(tmp_path, [vt])
    UP_ = noisy
    w0 = target_weight(vt, UP_)
    assert 0.1 < w0 < 0.9                                        # fractional weight
    r.decide("BTC-USD", UP_, UP_[-1], NOW)
    assert r.decide("BTC-USD", UP_, UP_[-1], NOW + timedelta(days=1)) == []      # same target: no trade
    for vol, expect_trade in ((0.25 * (w0 + 0.03) / w0, False), (0.25 * (w0 + 0.2) / w0, True),
                              (0.25 * (w0 - 0.1) / w0, True)):
        r.sleeves["BTC-USD"] = dataclasses.replace(vt, vol_target=vol)
        w = target_weight(r.sleeves["BTC-USD"], UP_)
        acts = r.decide("BTC-USD", UP_, UP_[-1], NOW + timedelta(days=2))
        assert bool(acts) == expect_trade
        if expect_trade:
            t = r.open_trade("BTC-USD")
            eq = r.sleeve_equity(r.sleeves["BTC-USD"], UP_[-1])
            assert t["remaining_qty"] * UP_[-1] / eq == pytest.approx(w, abs=0.001)


def test_scale_in_keeps_average_entry_and_pnl_exact(tmp_path):
    r = runner(tmp_path)
    r.decide("BTC-USD", UP, 100.0, NOW)
    t = r.open_trade("BTC-USD")
    r.gw.scale_in(t["id"], t["qty"], 200.0, NOW)                   # double up at twice the price
    t = r.gw.journal.get(t["id"])
    assert t["entry"] == pytest.approx(150.0)
    r.gw.reduce(t["id"], t["remaining_qty"], 300.0, "test", NOW)
    t = r.gw.journal.get(t["id"])
    assert t["status"] == "closed" and t["pnl"] == pytest.approx(150.0 * t["qty"], abs=0.01)


def test_disaster_stop_fires_and_waits_for_trend_reset(tmp_path):
    r = runner(tmp_path)
    r.decide("BTC-USD", UP, UP[-1], NOW)
    t = r.open_trade("BTC-USD")
    crash = t["stop"] * 0.98
    r.gw.on_bar("BTC-USD", Bar(NOW, crash, crash, crash, crash, 0), NOW + timedelta(hours=1))
    assert r.open_trade("BTC-USD") is None
    # still above the 100-day average on the next decision, but no re-entry after a stop-out
    acts = r.decide("BTC-USD", UP, UP[-1], NOW + timedelta(days=1))
    assert "waiting for the trend to reset" in acts[0] and r.open_trade("BTC-USD") is None
    r.decide("BTC-USD", DOWN, DOWN[-1], NOW + timedelta(days=2))          # signal goes flat
    acts = r.decide("BTC-USD", UP, UP[-1], NOW + timedelta(days=3))
    assert "PASS" in acts[0]


def test_swing_trade_is_not_flattened_at_end_of_day_or_partialled(tmp_path):
    risk = TrendRiskManager()
    gw = OrderGateway("trend-stock", AssetClass.STOCK, PaperBroker("p"), Journal(tmp_path / "j.db"), 6000, risk)
    r = TrendRunner(gw, [TrendSleeve("SPY", AssetClass.STOCK, "trend_sma", {"n": 100}, 1.0)])
    wed_1555 = datetime(2026, 12, 9, 15, 52, tzinfo=ET)
    assert "PASS" in r.decide("SPY", UP, UP[-1], wed_1555)[0]
    late = datetime(2026, 12, 9, 15, 58, tzinfo=ET)
    big = UP[-1] * 1.5   # far beyond any 2R target
    assert gw.on_bar("SPY", Bar(late - timedelta(minutes=5), big, big, big, big, 0), late) == []
    assert r.open_trade("SPY")["remaining_qty"] == r.open_trade("SPY")["qty"]


def test_trend_risk_blocks(tmp_path):
    r = runner(tmp_path)
    gw = r.gw
    bad = Signal("SOL-USD", CRYPTO, SETUP, 100, 75, target_notional=1000)
    assert "not in trend universe" in str(gw.check(bad, NOW))
    nostop = Signal("BTC-USD", CRYPTO, SETUP, 100, 0, target_notional=1000)
    assert "no valid stop" in str(gw.check(nostop, NOW))
    stock = OrderGateway("trend-stock", AssetClass.STOCK, PaperBroker("p"), gw.journal, 6000, TrendRiskManager())
    sat = datetime(2026, 12, 12, 15, 52, tzinfo=ET)
    assert "stock market closed" in str(stock.check(Signal("SPY", AssetClass.STOCK, SETUP, 600, 528,
                                                             target_notional=1000), sat))


def test_kill_switch_blocks_entries_and_adds_but_not_exits(tmp_path):
    r = runner(tmp_path)
    r.decide("BTC-USD", UP, UP[-1], NOW)
    t = r.open_trade("BTC-USD")
    r.gw.kill("test", NOW)
    with pytest.raises(BrokerSafetyError):
        r.gw.scale_in(t["id"], 1, UP[-1], NOW)
    acts = r.decide("BTC-USD", DOWN, DOWN[-1], NOW + timedelta(minutes=1))
    assert "trend off" in acts[0]
    assert "kill switch" in str(r.decide("BTC-USD", UP, UP[-1], NOW + timedelta(minutes=2))[0])


def test_drawdown_halt_and_human_resume(tmp_path):
    cfg = TrendRiskConfig(max_drawdown=0.2, daily_loss_limit=0.99)
    r = runner(tmp_path, cfg=cfg)
    r.decide("BTC-USD", UP, UP[-1], NOW)
    r.decide("BTC-USD", DOWN, DOWN[-1] * 0.1, NOW + timedelta(days=1))     # lose ~45% of the account
    later = NOW + timedelta(days=5)
    assert "drawdown" in r.decide("BTC-USD", UP, UP[-1], later)[0]
    r.gw.resume_after_drawdown("reviewed journal", later)
    assert "PASS" in r.decide("BTC-USD", UP, UP[-1], later + timedelta(minutes=1))[0]


def test_trend_accounts_dont_touch_day_trading_limits(tmp_path):
    r = runner(tmp_path)
    r.decide("BTC-USD", UP, UP[-1], NOW)
    day = OrderGateway("coinbase", CRYPTO, PaperBroker("p"), r.gw.journal, 3000, RiskManager())
    s = day.state(NOW)
    assert s.open_symbols == () and s.trades_today == 0


def test_runner_validates_configuration(tmp_path):
    with pytest.raises(ValueError):
        runner(tmp_path, [TrendSleeve("BTC-USD", CRYPTO, "trend_sma", {"n": 100}, 0.7),
                          TrendSleeve("ETH-USD", CRYPTO, "trend_sma", {"n": 100}, 0.7)])
    with pytest.raises(ValueError):
        TrendSleeve("BTC-USD", CRYPTO, "no_such_signal")
    with pytest.raises(TypeError):
        TrendRunner(OrderGateway("x", CRYPTO, PaperBroker("p"), Journal(tmp_path / "k.db"), 1, RiskManager()), [])


def test_decision_times_incl_holidays_and_early_close():
    assert decision_session(CRYPTO, datetime(2026, 12, 15, 0, 4, tzinfo=UTC)) is None
    assert decision_session(CRYPTO, datetime(2026, 12, 15, 0, 5, tzinfo=UTC)) == "2026-12-14"
    st = AssetClass.STOCK
    assert decision_session(st, datetime(2026, 12, 9, 15, 49, tzinfo=ET)) is None
    assert decision_session(st, datetime(2026, 12, 9, 15, 50, tzinfo=ET)) == "2026-12-09"
    assert decision_session(st, datetime(2026, 12, 9, 16, 0, tzinfo=ET)) is None
    assert decision_session(st, datetime(2026, 11, 27, 12, 52, tzinfo=ET)) == "2026-11-27"   # 1pm close
    assert decision_session(st, datetime(2026, 11, 26, 15, 52, tzinfo=ET)) is None           # Thanksgiving


@pytest.mark.skipif(not (HISTORY_DIR / "BTC-USD.csv").exists(), reason="no history")
def test_live_runner_matches_backtester_on_real_history(tmp_path):
    """Replay 2 years of real BTC closes day by day through gateway + journal: the result must
    match the backtester (same signal, same 0.4%/side cost) within 2%."""
    b = load_bars(HISTORY_DIR / "BTC-USD.csv")
    start = len(b.close) - 730
    params = {"fast": 10, "slow": 50}
    cfg = TrendRiskConfig(crypto_fee_rate=0.004, max_drawdown=0.99, daily_loss_limit=0.99)
    r = runner(tmp_path, [TrendSleeve("BTC-USD", CRYPTO, "ema_trend_volnorm", params, 1.0)], cfg=cfg, fee=0.004)
    for i in range(start, len(b.close)):
        day = datetime.fromisoformat(b.dates[i]).replace(tzinfo=UTC)
        c = b.close[i]
        r.gw.on_bar("BTC-USD", Bar(day, c, c, c, c, 0), day + timedelta(hours=23, minutes=59))
        r.decide("BTC-USD", b.close[:i + 1], c, day + timedelta(days=1, minutes=5))
    live = r.sleeve_equity(r.sleeves["BTC-USD"], b.close[-1]) / 10_000
    w = SIGNALS["ema_trend_volnorm"](b.close, **params)
    bt = run(b.slice(start, len(b.close)), w[start:], "bt", 0.004).equity[-1]
    trades = len(r.gw.journal.closed_trades()) + len(r.gw.journal.open_trades())
    assert live == pytest.approx(bt, rel=0.02) and trades >= 3
