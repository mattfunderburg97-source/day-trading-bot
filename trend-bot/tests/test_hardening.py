"""Scenario tests: things that go wrong when a bot runs unattended for months."""
import csv
import json
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from bot.brokers.paper import PaperBroker
from bot.data import CoinbaseFeed, FMPFeed, PriceFeed, SimulatedFeed
from bot.engine import Engine
from bot.guards import PriceGuard
from bot.journal import Journal
from bot.market_hours import is_market_open, nyse_early_closes, nyse_holidays
from bot.models import AssetClass, Instrument, Order, Side
from bot.notify import Notifier
from bot.risk import RiskLimits, RiskManager
from bot.strategies.target_weight import TargetWeight
from bot.webhook import Gate, Signal

ET = ZoneInfo("America/New_York")
UTC = timezone.utc
BTC = Instrument("BTC-USD", AssetClass.CRYPTO, qty_step=0.0001)
SPY = Instrument("SPY", AssetClass.STOCK)
WED_NOON = datetime(2026, 12, 9, 12, 0, tzinfo=ET)


class ScriptedFeed(PriceFeed):
    """Replays a list of prices per symbol (None = missing, Exception = feed error)."""
    def __init__(self, script):
        self.script, self.i = script, 0

    def price(self, inst):
        v = self.script[inst.symbol][min(self.i, len(self.script[inst.symbol]) - 1)]
        if isinstance(v, Exception):
            raise v
        return v

    def advance(self, open_symbols=None):
        self.i += 1


def engine(tmp_path, feed, strategies=(), limits=None, **kw):
    b = PaperBroker(100_000, slippage_bps=0, commissions={a: (0, 0) for a in AssetClass})
    return Engine([BTC, SPY], b, feed, Journal(tmp_path / "j.db", "t"),
                  RiskManager(limits or RiskLimits(max_order_notional=1e9, max_position_notional=1e9)),
                  list(strategies), default_qty={"BTC-USD": 0.1, "SPY": 10}, **kw)


# ---------------- holidays ----------------
def test_nyse_holidays_known_dates():
    assert date(2025, 4, 18) in nyse_holidays(2025)          # Good Friday
    assert date(2026, 7, 3) in nyse_holidays(2026)           # July 4 on Saturday -> observed Friday
    assert date(2027, 12, 24) in nyse_holidays(2027)         # Christmas on Saturday
    assert date(2027, 12, 31) not in nyse_holidays(2027)     # New Year 2028 is Saturday: not observed
    assert date(2026, 11, 27) in nyse_early_closes(2026)
    assert not is_market_open(AssetClass.STOCK, datetime(2026, 11, 26, 12, tzinfo=ET))     # Thanksgiving
    assert not is_market_open(AssetClass.STOCK, datetime(2026, 11, 27, 13, 30, tzinfo=ET))  # early close
    assert is_market_open(AssetClass.STOCK, datetime(2026, 11, 27, 12, 30, tzinfo=ET))
    assert is_market_open(AssetClass.CRYPTO, datetime(2026, 12, 25, 12, tzinfo=ET))


# ---------------- bad data ----------------
def test_price_guard_holds_spike_until_confirmed():
    g = PriceGuard(max_jump=0.2, confirm_ticks=3)
    assert g.check("X", 100, WED_NOON)[0] == 100
    assert g.check("X", 1, WED_NOON)[0] is None          # bad print
    assert g.check("X", 101, WED_NOON)[0] == 101          # back to normal, spike forgotten
    for _ in range(2):
        assert g.check("X", 50, WED_NOON)[0] is None      # real crash, unconfirmed
    assert g.check("X", 50.5, WED_NOON)[0] == 50.5        # confirmed on 3rd tick
    for bad in (0, -5, float("nan"), float("inf"), "abc", None):
        assert g.check("X", bad, WED_NOON)[0] is None


def test_bad_print_never_triggers_a_trade(tmp_path):
    """A one-tick 90% 'crash' must not fire the stop-loss / strategy."""
    seen = []

    class Spy:
        name, instruments = "spy", [BTC]
        def on_bar(self, inst, px, now, pos):
            seen.append(px)
            return []
    e = engine(tmp_path, ScriptedFeed({"BTC-USD": [50_000, 5_000, 50_100], "SPY": [700] * 3}), [Spy()])
    for k in range(3):
        e.step(WED_NOON + timedelta(minutes=k))
        e.feed.advance()
    assert seen == [50_000, 50_100]
    assert any("held for confirmation" in r["message"] for r in e.journal.query("SELECT message FROM events"))


def test_frozen_feed_blocks_trading_and_alerts(tmp_path):
    n = Notifier("https://example.invalid", sender=lambda t: None)
    e = engine(tmp_path, ScriptedFeed({"BTC-USD": [50_000] * 30, "SPY": [700] * 30}),
               guard=PriceGuard(max_stale_seconds=600), notifier=n)
    for k in range(15):
        e.step(WED_NOON + timedelta(minutes=k))
    e.signals.put(Signal("BTC-USD", "buy", 0.1))
    e.step(WED_NOON + timedelta(minutes=16))
    assert e.broker.positions() == []                       # signal could not be priced -> not filled
    assert "BTC-USD" in e.status()["data_issues"]
    assert any("frozen" in m for m in n.sent)


def test_feed_exceptions_dont_crash_tick(tmp_path):
    e = engine(tmp_path, ScriptedFeed({"BTC-USD": [TimeoutError("down")], "SPY": [700]}))
    e.safe_step(WED_NOON)
    assert e.errors == 0 and "BTC-USD" in e.status()["data_issues"]


def test_dead_http_feed_backs_off():
    calls = []

    def fetch(url):
        calls.append(url)
        raise TimeoutError("no route")
    f = CoinbaseFeed(fetch=fetch)
    for _ in range(5):
        with pytest.raises(Exception):
            f.price(BTC)
    assert len(calls) == 1                                  # only the first attempt hit the network


def test_live_feeds_parse_real_response_shapes():
    assert CoinbaseFeed(fetch=lambda u: {"price": "47580.05", "size": "0.1"}).price(BTC) == 47580.05
    f = FMPFeed("k", fetch=lambda u: [{"symbol": "SPY", "price": 705.29, "volume": 1}])
    assert f.price(SPY) == 705.29
    assert FMPFeed("k", fetch=lambda u: []).price(SPY) is None
    with pytest.raises(ValueError):
        FMPFeed("")


# ---------------- restarts ----------------
def test_restart_restores_positions_cash_and_halt(tmp_path):
    st = tmp_path / "state.json"
    feed = ScriptedFeed({"BTC-USD": [50_000] * 5, "SPY": [700] * 5})
    e1 = engine(tmp_path, feed, state_path=st)
    e1.signals.put(Signal("SPY", "buy", 10))
    e1.step(WED_NOON)
    e1.risk.halted_drawdown = True
    e1.save_state()
    cash = e1.broker.cash()

    e2 = engine(tmp_path, ScriptedFeed({"BTC-USD": [50_000], "SPY": [700]}), state_path=st)
    assert e2.restore_state(WED_NOON)
    assert e2.broker.position("SPY").qty == 10 and e2.broker.cash() == pytest.approx(cash)
    assert e2.risk.halted                                   # a drawdown halt must survive a restart


def test_corrupt_state_file_starts_fresh_instead_of_crashing(tmp_path):
    st = tmp_path / "state.json"
    st.write_text("{not json")
    e = engine(tmp_path, ScriptedFeed({"BTC-USD": [1], "SPY": [1]}), state_path=st)
    assert e.restore_state(WED_NOON) is False and e.broker.cash() == 100_000


# ---------------- crashes & alerts ----------------
def test_flash_crash_triggers_daily_halt_and_alert(tmp_path):
    n = Notifier("https://example.invalid", sender=lambda t: None)
    prices = [50_000, 50_000] + [10_000] * 5
    e = engine(tmp_path, ScriptedFeed({"BTC-USD": prices, "SPY": [700] * 7}),
               limits=RiskLimits(max_order_notional=1e9, max_position_notional=1e9, max_daily_loss_pct=0.03), notifier=n)
    e.signals.put(Signal("BTC-USD", "buy", 1.0))
    for k in range(7):
        e.step(WED_NOON + timedelta(minutes=k))
        e.feed.advance()
    assert e.risk.halted and any("HALT" in m for m in n.sent)
    e.signals.put(Signal("BTC-USD", "buy", 0.1))            # new risk blocked
    e.signals.put(Signal("BTC-USD", "close"))               # exiting allowed
    e.step(WED_NOON + timedelta(minutes=8))
    assert e.broker.positions() == []


def test_notifier_dedupes_and_never_raises():
    def boom(_):
        raise OSError("network down")
    n = Notifier("https://example.invalid", min_repeat_seconds=900, sender=boom)
    assert n.send("x", wait=True) is True
    assert n.send("x") is False                             # repeated within 15 min
    assert Notifier("").send("x") is False                  # disabled


def test_webhook_gate_rate_limit_and_duplicates():
    g = Gate(max_per_minute=3)
    assert g.allow("a", now=0)[0] and not g.allow("a", now=1)[0]
    assert g.allow(None, now=2)[0] and g.allow(None, now=3)[0]
    assert g.allow(None, now=4) == (False, "rate limit")
    assert g.allow(None, now=61)[0]                          # window slides


# ---------------- target-weight strategy (shared with backtester) ----------------
def write_hist(d, sym, closes):
    d.mkdir(exist_ok=True)
    with (d / f"{sym}.csv").open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["date", "open", "high", "low", "close", "volume"])
        for i, c in enumerate(closes):
            w.writerow([f"d{i}", c, c, c, c, 0])


def test_target_weight_syncs_on_start_and_rebalances_daily(tmp_path):
    write_hist(tmp_path / "h", "BTC-USD", [100 + i for i in range(300)])      # steady uptrend
    s = TargetWeight([BTC], "trend_sma", {"n": 50}, allocation=10_000, history_dir=tmp_path / "h")
    t0 = datetime(2026, 12, 9, 10, tzinfo=UTC)
    o = s.on_bar(BTC, 400, t0, None)                       # start-up sync: buy now
    assert o and o[0].side == Side.BUY and o[0].qty == pytest.approx(25.0)
    assert s.on_bar(BTC, 401, t0 + timedelta(hours=1), None) == []              # no intraday churn
    assert len(s.closes["BTC-USD"]) == 300                                      # provisional price not stored
    # UTC midnight: yesterday's last price becomes a close; a collapse below trend -> sell all
    from bot.models import Position
    pos = Position(BTC, 25.0, 400.0)
    s.on_bar(BTC, 100, t0 + timedelta(hours=13), pos)
    o = s.on_bar(BTC, 100, datetime(2026, 12, 10, 0, 1, tzinfo=UTC), pos)
    assert s.closes["BTC-USD"][-1] == 100 and o[0].side == Side.SELL and o[0].qty == 25.0


def test_target_weight_stock_decides_before_close_incl_early_close(tmp_path):
    write_hist(tmp_path / "h", "SPY", [100 + i for i in range(300)])
    s = TargetWeight([SPY], "trend_sma", {"n": 50}, allocation=40_000, history_dir=tmp_path / "h")
    s._synced.add("SPY")                                   # skip start-up sync for this test
    assert s.on_bar(SPY, 400, datetime(2026, 11, 27, 12, 0, tzinfo=ET), None) == []
    o = s.on_bar(SPY, 400, datetime(2026, 11, 27, 12, 50, tzinfo=ET), None)     # early close day: 12:50
    assert o and o[0].qty == 100
    assert s.on_bar(SPY, 400, datetime(2026, 11, 27, 12, 55, tzinfo=ET), None) == []  # once per day


def test_target_weight_matches_backtester_signal(tmp_path):
    """Live strategy's target must equal the backtester's weight for the same history."""
    from bot.signals import ema_trend_volnorm
    import math
    closes = [100 * math.exp(0.002 * i + 0.05 * math.sin(i / 9)) for i in range(400)]
    write_hist(tmp_path / "h", "BTC-USD", closes)
    s = TargetWeight([BTC], "ema_trend_volnorm", {"fast": 10, "slow": 50}, allocation=100_000,
                     history_dir=tmp_path / "h", min_trade_pct=0)
    px = closes[-1] * 1.01
    o = s.on_bar(BTC, px, datetime(2026, 12, 9, 10, tzinfo=UTC), None)
    w = ema_trend_volnorm(closes + [px], fast=10, slow=50)[-1]
    expected = round(w * 100_000 / px / 0.0001) * 0.0001
    assert o[0].qty == pytest.approx(expected)


def test_target_weight_state_roundtrip(tmp_path):
    s = TargetWeight([BTC], "buy_hold", allocation=1000, history_dir=None)
    s.closes["BTC-USD"] = [1.0, 2.0]
    s.last_day["BTC-USD"] = "2026-12-09"
    s2 = TargetWeight([BTC], "buy_hold", allocation=1000, history_dir=None)
    s2.load_state(json.loads(json.dumps(s.state())))
    assert s2.closes["BTC-USD"] == [1.0, 2.0] and s2.last_day == s.last_day


def test_unknown_signal_rejected():
    with pytest.raises(ValueError):
        TargetWeight([BTC], "moonshot")
