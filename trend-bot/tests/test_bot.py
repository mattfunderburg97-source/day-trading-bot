import json
import queue
import threading
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import pytest

from bot.app import build_engine, load_config
from bot.brokers.live_stubs import CoinbaseBroker, WebullBroker
from bot.brokers.paper import PaperBroker
from bot.data import SimulatedFeed
from bot.engine import Engine
from bot.journal import Journal
from bot.market_hours import is_market_open
from bot.models import AssetClass, Instrument, Order, OrderStatus, OrderType, Side
from bot.report import build_dashboard
from bot.risk import RiskLimits, RiskManager
from bot.webhook import BotServer, Signal, parse_signal

ET = ZoneInfo("America/New_York")
BTC = Instrument("BTC-USD", AssetClass.CRYPTO, qty_step=0.0001)
SPY = Instrument("SPY", AssetClass.STOCK)
OPT = Instrument("SPY-C620", AssetClass.OPTION, multiplier=100)
MES = Instrument("MES", AssetClass.FUTURE, multiplier=5, margin_per_contract=2500)
WED_NOON = datetime(2026, 12, 9, 12, 0, tzinfo=ET)


def broker(**kw):
    return PaperBroker(starting_cash=100_000, slippage_bps=0, commissions={a: (0, 0) for a in AssetClass}, **kw)


# ---------- market hours ----------
@pytest.mark.parametrize("ac,when,expected", [
    (AssetClass.CRYPTO, datetime(2026, 12, 13, 3, 0, tzinfo=ET), True),      # Sunday 3am
    (AssetClass.STOCK, datetime(2026, 12, 9, 9, 29, tzinfo=ET), False),
    (AssetClass.STOCK, datetime(2026, 12, 9, 9, 30, tzinfo=ET), True),
    (AssetClass.STOCK, datetime(2026, 12, 9, 16, 0, tzinfo=ET), False),
    (AssetClass.OPTION, datetime(2026, 12, 12, 12, 0, tzinfo=ET), False),    # Saturday
    (AssetClass.FUTURE, datetime(2026, 12, 13, 17, 59, tzinfo=ET), False),   # Sunday pre-open
    (AssetClass.FUTURE, datetime(2026, 12, 13, 18, 0, tzinfo=ET), True),
    (AssetClass.FUTURE, datetime(2026, 12, 9, 17, 30, tzinfo=ET), False),    # daily halt
    (AssetClass.FUTURE, datetime(2026, 12, 9, 2, 0, tzinfo=ET), True),       # overnight
    (AssetClass.FUTURE, datetime(2026, 12, 11, 17, 0, tzinfo=ET), False),    # Friday close
])
def test_market_hours(ac, when, expected):
    assert is_market_open(ac, when) is expected


def test_market_hours_requires_timezone():
    with pytest.raises(ValueError):
        is_market_open(AssetClass.STOCK, datetime(2026, 12, 9, 12))


# ---------- paper broker accounting ----------
def test_stock_round_trip_pnl_and_cash():
    b = broker()
    b.submit(Order(SPY, Side.BUY, 10), 100, WED_NOON)
    assert b.cash() == pytest.approx(99_000)
    b.on_price(SPY, 110, WED_NOON)
    assert b.equity() == pytest.approx(100_100)
    fills = b.submit(Order(SPY, Side.SELL, 10), 110, WED_NOON)
    assert fills[0].realized_pnl == pytest.approx(100)
    assert b.cash() == pytest.approx(100_100) and b.positions() == []


def test_option_multiplier_and_per_contract_fee():
    b = PaperBroker(100_000, slippage_bps=0)
    f = b.submit(Order(OPT, Side.BUY, 2), 5.0, WED_NOON)[0]
    assert f.commission == pytest.approx(1.30)
    assert b.cash() == pytest.approx(100_000 - 2 * 5 * 100 - 1.30)


def test_futures_are_margined_not_cash_settled():
    b = broker()
    b.submit(Order(MES, Side.SELL, 2), 6000, WED_NOON)           # short allowed for futures
    assert b.cash() == pytest.approx(100_000)                     # no notional cash movement
    b.on_price(MES, 5990, WED_NOON)
    assert b.equity() == pytest.approx(100_000 + 10 * 2 * 5)      # short gains when price falls
    f = b.submit(Order(MES, Side.BUY, 2), 5990, WED_NOON)[0]
    assert f.realized_pnl == pytest.approx(100) and b.cash() == pytest.approx(100_100)


def test_futures_margin_limit():
    b = PaperBroker(5_000, slippage_bps=0, commissions={a: (0, 0) for a in AssetClass})
    o = Order(MES, Side.BUY, 3)                                   # needs 7,500 margin
    assert b.submit(o, 6000, WED_NOON) == [] and o.status == OrderStatus.REJECTED
    assert "margin" in o.reject_reason


def test_position_flip_resets_avg_price():
    b = broker()
    b.submit(Order(MES, Side.BUY, 1), 100, WED_NOON)
    f = b.submit(Order(MES, Side.SELL, 3), 110, WED_NOON)[0]
    p = b.position("MES")
    assert f.realized_pnl == pytest.approx(50) and p.qty == -2 and p.avg_price == 110


def test_crypto_short_rejected_and_fractional_ok():
    b = broker()
    o = Order(BTC, Side.SELL, 0.01)
    b.submit(o, 90_000, WED_NOON)
    assert o.status == OrderStatus.REJECTED and "short" in o.reject_reason
    assert b.submit(Order(BTC, Side.BUY, 0.0123), 90_000, WED_NOON)


def test_bad_qty_step_rejected():
    b = broker()
    o = Order(BTC, Side.BUY, 0.00015)
    b.submit(o, 90_000, WED_NOON)
    assert o.status == OrderStatus.REJECTED


def test_insufficient_cash():
    b = broker()
    o = Order(SPY, Side.BUY, 1000)
    b.submit(o, 600, WED_NOON)
    assert o.status == OrderStatus.REJECTED and b.cash() == 100_000


def test_limit_order_rests_then_fills_at_limit():
    b = broker()
    o = Order(SPY, Side.BUY, 5, OrderType.LIMIT, limit_price=95)
    assert b.submit(o, 100, WED_NOON) == [] and o.status == OrderStatus.PENDING
    assert b.on_price(SPY, 96, WED_NOON) == []
    fills = b.on_price(SPY, 94, WED_NOON)
    assert fills[0].price == pytest.approx(94)


def test_resting_orders_dont_fill_when_market_closed():
    b = broker()
    b.submit(Order(SPY, Side.BUY, 5, OrderType.LIMIT, limit_price=95), 100, WED_NOON)
    assert b.on_price(SPY, 90, WED_NOON, market_open=False) == []
    assert len(b.on_price(SPY, 90, WED_NOON, market_open=True)) == 1


def test_stop_order_triggers():
    b = broker()
    b.submit(Order(SPY, Side.BUY, 5), 100, WED_NOON)
    b.submit(Order(SPY, Side.SELL, 5, OrderType.STOP, stop_price=97), 100, WED_NOON)
    assert b.on_price(SPY, 98, WED_NOON) == []
    assert len(b.on_price(SPY, 96, WED_NOON)) == 1 and b.positions() == []


def test_slippage_hurts_both_sides():
    b = PaperBroker(100_000, slippage_bps=10, commissions={a: (0, 0) for a in AssetClass})
    buy = b.submit(Order(SPY, Side.BUY, 10), 100, WED_NOON)[0]
    sell = b.submit(Order(SPY, Side.SELL, 10), 100, WED_NOON)[0]
    assert buy.price > 100 > sell.price and b.cash() < 100_000


# ---------- risk ----------
def test_risk_blocks_closed_market_and_large_orders():
    r, b = RiskManager(RiskLimits(max_order_notional=1000)), broker()
    sat = datetime(2026, 12, 12, 12, tzinfo=ET)
    assert not r.check(Order(SPY, Side.BUY, 1), b, 100, sat)[0]
    ok, why = r.check(Order(SPY, Side.BUY, 20), b, 100, WED_NOON)
    assert not ok and "notional" in why


def test_daily_loss_halt_allows_only_reducing_and_resets_next_day():
    r, b = RiskManager(RiskLimits(max_daily_loss_pct=0.02)), broker()
    b.submit(Order(SPY, Side.BUY, 10), 100, WED_NOON)
    r.update_equity(100_000, WED_NOON)
    events = r.update_equity(97_000, WED_NOON + timedelta(hours=1))
    assert r.halted and any("HALT" in e for e in events)
    assert not r.check(Order(SPY, Side.BUY, 1), b, 100, WED_NOON)[0]
    assert r.check(Order(SPY, Side.SELL, 10), b, 100, WED_NOON)[0]      # can still exit
    r.update_equity(97_000, WED_NOON + timedelta(days=1))
    assert not r.halted


def test_drawdown_halt_persists_across_days():
    r = RiskManager(RiskLimits(max_daily_loss_pct=0.5, max_drawdown_pct=0.10))
    r.update_equity(100_000, WED_NOON)
    r.update_equity(120_000, WED_NOON + timedelta(days=1))
    r.update_equity(107_000, WED_NOON + timedelta(days=2))
    assert r.halted
    r.update_equity(107_000, WED_NOON + timedelta(days=3))
    assert r.halted
    r.reset_drawdown_halt()
    assert not r.halted


def test_max_open_positions():
    r, b = RiskManager(RiskLimits(max_open_positions=1)), broker()
    b.submit(Order(SPY, Side.BUY, 1), 100, WED_NOON)
    ok, why = r.check(Order(BTC, Side.BUY, 0.01), b, 90_000, WED_NOON)
    assert not ok and "max open positions" in why


# ---------- webhook ----------
SECRET = "s" * 32


def test_parse_signal_validation():
    syms = {"BTC-USD"}
    assert parse_signal({"secret": SECRET, "symbol": "btc-usd", "action": "BUY", "qty": "0.5"}, SECRET, syms) \
        == Signal("BTC-USD", "buy", 0.5)
    with pytest.raises(PermissionError):
        parse_signal({"secret": "nope", "symbol": "BTC-USD", "action": "buy"}, SECRET, syms)
    for bad in [{"symbol": "DOGE", "action": "buy"}, {"symbol": "BTC-USD", "action": "yolo"},
                {"symbol": "BTC-USD", "action": "buy", "qty": -1},
                {"symbol": "BTC-USD", "action": "buy", "order_type": "limit"}]:
        with pytest.raises(ValueError):
            parse_signal({"secret": SECRET, **bad}, SECRET, syms)
    with pytest.raises(ValueError):
        parse_signal({"secret": ""}, "", syms)    # unset secret rejects everything


def test_webhook_server_end_to_end():
    q, logs = queue.Queue(), []
    srv = BotServer("127.0.0.1", 0, SECRET, {"BTC-USD"}, q, lambda: {"ok": True},
                    lambda: "<html>dash</html>", lambda m, l: logs.append((l, m)))
    port = srv.httpd.server_address[1]
    srv.start()
    try:
        def post(body):
            req = urllib.request.Request(f"http://127.0.0.1:{port}/webhook", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            try:
                return urllib.request.urlopen(req, timeout=5).status
            except urllib.error.HTTPError as e:
                return e.code
        assert post({"secret": SECRET, "symbol": "BTC-USD", "action": "buy"}) == 202
        assert post({"secret": "wrong", "symbol": "BTC-USD", "action": "buy"}) == 401
        assert post({"secret": SECRET, "symbol": "XXX", "action": "buy"}) == 400
        assert q.qsize() == 1
        health = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5).read())
        assert health == {"ok": True}
    finally:
        srv.stop()


# ---------- engine + journal ----------
def make_engine(tmp_path, strategies=None, limits=None):
    insts = [BTC, SPY, MES]
    feed = SimulatedFeed({"BTC-USD": 90_000, "SPY": 600, "MES": 6000}, seed=1)
    return Engine(insts, broker(), feed, Journal(tmp_path / "j.db", "t"),
                  RiskManager(limits or RiskLimits(max_order_notional=1e9, max_position_notional=1e9)),
                  strategies or [], default_qty={"BTC-USD": 0.01, "SPY": 5, "MES": 1})


def test_engine_webhook_signal_to_fill_is_journaled(tmp_path):
    e = make_engine(tmp_path)
    e.signals.put(Signal("BTC-USD", "buy", 0.02))
    e.step(WED_NOON)
    e.signals.put(Signal("BTC-USD", "close"))
    e.step(WED_NOON + timedelta(minutes=1))
    fills = e.journal.query("SELECT side, qty FROM fills")
    assert [(f["side"], f["qty"]) for f in fills] == [("buy", 0.02), ("sell", 0.02)]
    assert e.broker.positions() == []


def test_engine_survives_strategy_crash(tmp_path):
    class Boom:
        name, instruments = "boom", [SPY]
        def on_bar(self, *a):
            raise RuntimeError("kaboom")
    e = make_engine(tmp_path, strategies=[Boom()])
    e.safe_step(WED_NOON)
    errs = e.journal.query("SELECT message FROM events WHERE level='ERROR'")
    assert errs and "kaboom" in errs[0]["message"] and e.ticks == 1


def test_engine_logs_risk_rejections(tmp_path):
    e = make_engine(tmp_path, limits=RiskLimits(max_order_notional=100))
    e.signals.put(Signal("SPY", "buy", 5))
    e.step(WED_NOON)
    r = e.journal.query("SELECT status, reject_reason FROM orders")[0]
    assert r["status"] == "rejected" and r["reject_reason"].startswith("risk:")


def test_full_simulation_from_config(tmp_path):
    cfg = load_config("config.yaml")
    # Add the demo strategy on every symbol so all four asset classes exercise the order path
    # (the researched trend sleeves are correctly flat right now: all three markets are below trend).
    cfg["strategies"] = cfg["strategies"] + [{"name": "demo_all", "type": "sma_cross", "symbols": ["BTC-USD", "ETH-USD", "SPY", "AAPL"],
                                              "params": {"fast": 20, "slow": 60}}]
    e = build_engine(cfg, run_id="test", journal_path=str(tmp_path / "j.db"), seed=3, force_sim=True, state_path=None)
    e.heartbeat_path = tmp_path / "hb.json"
    e.run_simulation(datetime(2026, 12, 7, 5, tzinfo=timezone.utc), steps=2016, minutes_per_step=5)
    assert e.errors == 0
    classes = {r["asset_class"] for r in e.journal.query("SELECT DISTINCT asset_class FROM fills")}
    assert classes == {"crypto", "stock", "option", "future"}, classes
    # Accounting identity: equity = cash + open position value
    assert e.broker.equity() == pytest.approx(
        e.broker.cash() + sum(p.unrealized_pnl(e.broker.last_price(p.instrument.symbol)) if p.instrument.is_margined
                              else p.market_value(e.broker.last_price(p.instrument.symbol))
                              for p in e.broker.positions()))
    html = build_dashboard(e.journal, cfg["starting_cash"], e.status())
    assert "<svg" in html and "Recent fills" in html
    assert json.loads((tmp_path / "hb.json").read_text())["ticks"] == 2016


def test_live_brokers_refuse_to_start():
    for cls in (WebullBroker, CoinbaseBroker):
        with pytest.raises(NotImplementedError):
            cls()


def test_journal_is_thread_safe(tmp_path):
    j = Journal(tmp_path / "j.db", "t")
    threads = [threading.Thread(target=lambda: [j.log_event(WED_NOON, "x") for _ in range(50)]) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert j.query("SELECT COUNT(*) c FROM events")[0]["c"] == 400


def test_sim_prices_freeze_while_market_closed():
    feed = SimulatedFeed({"SPY": 600, "BTC-USD": 90_000}, seed=1)
    feed.advance(open_symbols={"BTC-USD"})
    assert feed.price(SPY) == 600 and feed.price(BTC) != 90_000
