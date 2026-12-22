"""Webhook, Alpaca paper adapter, market calendar, price guard, notifier, early-close rulebook."""
import json
import queue
import urllib.error
import urllib.request
from datetime import date, datetime

import pytest

from tradebot.brokers import PaperBroker
from tradebot.brokers.alpaca_paper import AlpacaPaperBroker, alpaca_symbol
from tradebot.brokers.base import BrokerSafetyError
from tradebot.gateway import OrderGateway
from tradebot.guards import PriceGuard
from tradebot.indicators import ET
from tradebot.journal import Journal
from tradebot.market_hours import (is_stock_market_open, nyse_early_closes, nyse_holidays,
                                   shift_for_early_close)
from tradebot.models import AssetClass, Bar, OrderPlan, Signal
from tradebot.notify import Notifier
from tradebot.risk import RiskManager
from tradebot.webhook import Gate, WebhookServer, parse_alert

SECRET = "s3cret-s3cret-s3cret"
GOOD = {"secret": SECRET, "id": "1", "symbol": "btc-usd", "setup": "breakout", "entry": 100, "stop": 95,
        "target": 115}


# ---------------- webhook ----------------
def test_parse_alert_builds_a_rulebook_signal():
    sig, aid = parse_alert(dict(GOOD), SECRET)
    assert (sig.symbol, sig.asset_class, sig.setup, sig.stop, sig.target2, aid) == \
           ("BTC-USD", AssetClass.CRYPTO, "TV: breakout", 95.0, 115.0, "1")
    sig, _ = parse_alert({**GOOD, "symbol": "AAPL", "exit_by_et": "11:30"}, SECRET)
    assert sig.asset_class is AssetClass.STOCK and sig.exit_by_et == "11:30"


@pytest.mark.parametrize("change, err", [
    ({"secret": "nope"}, PermissionError), ({"stop": None}, ValueError), ({"entry": "abc"}, ValueError),
    ({"entry": float("nan")}, ValueError), ({"target": -1}, ValueError), ({"side": "short"}, ValueError),
    ({"symbol": "BTC USD; drop"}, ValueError), ({"exit_by_et": "25:00"}, ValueError),
])
def test_parse_alert_rejects_bad_input(change, err):
    with pytest.raises(err):
        parse_alert({**GOOD, **change}, SECRET)
    with pytest.raises(ValueError):
        parse_alert(dict(GOOD), "")                                  # secret not configured


def test_gate_rate_limit_and_duplicates():
    g = Gate(max_per_minute=3)
    assert g.allow("a", now=0)[0] and not g.allow("a", now=1)[0]
    assert g.allow(None, now=2)[0] and g.allow(None, now=3)[0]
    assert g.allow(None, now=4) == (False, "rate limit")
    assert g.allow(None, now=61)[0]


def test_webhook_server_end_to_end():
    q: queue.Queue = queue.Queue()
    srv = WebhookServer("127.0.0.1", 0, SECRET, q, lambda: {"ok": True}, log_fn=lambda *_: None)
    srv.start()
    base = f"http://127.0.0.1:{srv.port}"

    def post(body):
        req = urllib.request.Request(base + "/webhook", data=json.dumps(body).encode(), method="POST",
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        assert post(GOOD) == 202 and q.get_nowait().symbol == "BTC-USD"
        assert post(GOOD) == 200 and q.empty()                        # duplicate id ignored
        assert post({**GOOD, "id": "2", "secret": "x"}) == 401
        assert post({**GOOD, "id": "3", "stop": None}) == 400
        with urllib.request.urlopen(base + "/health", timeout=5) as r:
            assert json.loads(r.read()) == {"ok": True}
    finally:
        srv.stop()


# ---------------- Alpaca paper ----------------
class FakeAlpaca:
    def __init__(self):
        self.calls = []

    def __call__(self, method, path, body=None):
        self.calls.append((method, path, body))
        if method == "POST":
            return {"id": f"o{len(self.calls)}", "status": "filled", "filled_avg_price": "101.5"}
        return {"status": "ACTIVE", "equity": "100000"}


def test_alpaca_is_locked_to_paper_host():
    with pytest.raises(BrokerSafetyError):
        AlpacaPaperBroker(base_url="https://api.alpaca.markets", request=FakeAlpaca())
    with pytest.raises(BrokerSafetyError):
        AlpacaPaperBroker(key_id="", secret="")                       # no keys, no broker
    assert alpaca_symbol("BTC-USD") == "BTC/USD" and alpaca_symbol("spy") == "SPY"


def test_alpaca_stock_entry_places_backup_stop_and_exit_cancels_it():
    fake = FakeAlpaca()
    b = AlpacaPaperBroker(request=fake, poll_seconds=0)
    sig = Signal("SPY", AssetClass.STOCK, "D: Daily trend", 100.0, 88.0)
    f = b.place_entry(OrderPlan(sig, 3, 36, 300))
    assert (f.price, f.status) == (101.5, "filled")
    order, stop = fake.calls[0][2], fake.calls[1][2]
    assert order["side"] == "buy" and order["type"] == "market" and order["qty"] == "3"
    assert stop["type"] == "stop" and stop["stop_price"] == "88.00"
    b.place_exit("SPY", 3, 120.0, "trend off")
    assert fake.calls[2][:2] == ("DELETE", "/v2/orders/o2") and fake.calls[3][2]["side"] == "sell"


def test_alpaca_crypto_uses_pair_symbol_gtc_and_no_broker_stop():
    fake = FakeAlpaca()
    b = AlpacaPaperBroker(request=fake, poll_seconds=0)
    b.place_entry(OrderPlan(Signal("BTC-USD", AssetClass.CRYPTO, "D: Daily trend", 100.0, 75.0), 0.5, 12.5, 50))
    assert len(fake.calls) == 1 and fake.calls[0][2]["symbol"] == "BTC/USD"
    assert fake.calls[0][2]["time_in_force"] == "gtc"


def test_alpaca_works_behind_the_gateway(tmp_path):
    from tradebot.risk import TrendRiskManager
    gw = OrderGateway("trend-stock", AssetClass.STOCK, AlpacaPaperBroker(request=FakeAlpaca(), poll_seconds=0),
                      Journal(tmp_path / "j.db"), 6000, TrendRiskManager())
    d = gw.submit(Signal("SPY", AssetClass.STOCK, "D: Daily trend", 100.0, 88.0, target_notional=3000),
                  datetime(2026, 12, 9, 15, 52, tzinfo=ET))
    assert d.approved and gw.journal.open_trades()[0]["entry"] == 101.5


def test_alpaca_refusing_an_entry_is_a_block_not_a_crash(tmp_path):
    from tradebot.risk import TrendRiskManager

    def refuse(method, path, body=None):
        raise RuntimeError("Alpaca POST /v2/orders: HTTP 403 b'potential wash trade detected'")
    gw = OrderGateway("trend-stock", AssetClass.STOCK, AlpacaPaperBroker(request=refuse, poll_seconds=0),
                      Journal(tmp_path / "j.db"), 6000, TrendRiskManager())
    now = datetime(2026, 12, 9, 15, 52, tzinfo=ET)
    d = gw.submit(Signal("SPY", AssetClass.STOCK, "D: Daily trend", 100.0, 88.0, target_notional=3000), now)
    assert not d.approved and "wash trade" in d.reasons[0]
    assert gw.journal.open_trades() == []
    assert gw.journal.events(limit=1)[0]["kind"] == "block"


# ---------------- calendar + rulebook early close ----------------
def test_nyse_holidays_and_early_closes():
    assert date(2025, 4, 18) in nyse_holidays(2025)            # Good Friday
    assert date(2026, 7, 3) in nyse_holidays(2026)             # July 4 on Saturday -> observed Friday
    assert date(2027, 12, 31) not in nyse_holidays(2027)       # New Year 2028 on Saturday: not observed
    assert date(2026, 11, 27) in nyse_early_closes(2026)
    assert not is_stock_market_open(datetime(2026, 11, 26, 12, tzinfo=ET))
    assert not is_stock_market_open(datetime(2026, 11, 27, 13, 30, tzinfo=ET))
    assert shift_for_early_close("15:55", date(2026, 11, 27)) == "12:55"
    assert shift_for_early_close("15:55", date(2026, 11, 30)) == "15:55"


def _stock_gw(tmp_path):
    return OrderGateway("webull", AssetClass.STOCK, PaperBroker("p"), Journal(tmp_path / "j.db"), 10000, RiskManager())


def test_rulebook_blocks_stock_entries_on_holidays_and_after_early_close(tmp_path):
    gw = _stock_gw(tmp_path)
    sig = Signal("AAPL", AssetClass.STOCK, "A: ORB", 100.0, 99.0, target2=103.0)
    assert "holiday" in str(gw.check(sig, datetime(2026, 11, 26, 10, 30, tzinfo=ET)))      # Thanksgiving
    assert "12:30" in str(gw.check(sig, datetime(2026, 11, 27, 12, 45, tzinfo=ET)))        # early close
    assert gw.check(sig, datetime(2026, 11, 27, 10, 30, tzinfo=ET)).approved


def test_rulebook_flattens_early_on_early_close_days(tmp_path):
    gw = _stock_gw(tmp_path)
    sig = Signal("AAPL", AssetClass.STOCK, "A: ORB", 100.0, 99.0, target2=103.0)
    gw.submit(sig, datetime(2026, 11, 27, 10, 30, tzinfo=ET))
    acts = gw.on_bar("AAPL", Bar(datetime(2026, 11, 27, 12, 50, tzinfo=ET), 100.5, 100.6, 100.4, 100.5, 1))
    assert acts and "early close" in acts[0]


def test_alert_hook_reports_trades_and_never_breaks_trading(tmp_path):
    got = []
    gw = _stock_gw(tmp_path)
    gw.alert = got.append
    gw.submit(Signal("AAPL", AssetClass.STOCK, "A: ORB", 100.0, 99.0, target2=103.0),
              datetime(2026, 12, 8, 10, 30, tzinfo=ET))
    assert got and "bought" in got[0]
    gw.alert = lambda _t: 1 / 0
    gw.kill("test", datetime(2026, 12, 8, 10, 31, tzinfo=ET))       # must not raise


# ---------------- guard + notifier ----------------
def test_price_guard_holds_spike_until_confirmed():
    now = datetime(2026, 12, 9, 12, tzinfo=ET)
    g = PriceGuard(max_jump=0.2, confirm_ticks=3)
    assert g.check("X", 100, now)[0] == 100
    assert g.check("X", 1, now)[0] is None
    assert g.check("X", 101, now)[0] == 101
    for _ in range(2):
        assert g.check("X", 50, now)[0] is None
    assert g.check("X", 50.5, now)[0] == 50.5
    for bad in (0, -5, float("nan"), float("inf"), "abc", None):
        assert g.check("X", bad, now)[0] is None


def test_notifier_dedupes_and_never_raises():
    def boom(_):
        raise OSError("network down")
    n = Notifier("https://example.invalid", min_repeat_seconds=900, sender=boom)
    assert n.send("x", wait=True) is True
    assert n.send("x") is False
    assert Notifier("").send("x") is False


def test_alpaca_without_server_stops_only_sends_market_orders():
    # stocks autopilot mode: the gateway watches the stop, Alpaca only sees buys/sells
    fake = FakeAlpaca()
    b = AlpacaPaperBroker(request=fake, poll_seconds=0, server_stops=False)
    sig = Signal("SPY", AssetClass.STOCK, "J: ceiling target", 100.0, 98.0)
    b.place_entry(OrderPlan(sig, 3, 6, 300))
    b.update_stop("SPY", 3, 100.0)
    b.place_exit("SPY", 3, 104.0, "target")
    assert [c[2]["type"] for c in fake.calls if c[0] == "POST"] == ["market", "market"]
    assert not any(c[0] == "DELETE" for c in fake.calls)


def test_stock_broker_comes_from_env(monkeypatch, tmp_path):
    from tradebot import cli
    from tradebot.brokers import PaperBroker
    from tradebot.journal import Journal
    j = Journal(str(tmp_path / "j.db"))
    monkeypatch.delenv("TRADEBOT_STOCK_BROKER", raising=False)
    assert isinstance(cli._gateway(AssetClass.STOCK, None, True, j).broker, PaperBroker)
    monkeypatch.setenv("TRADEBOT_STOCK_BROKER", "alpaca")
    monkeypatch.setenv("APCA_API_KEY_ID", "test-id")
    monkeypatch.setenv("APCA_API_SECRET_KEY", "test-secret")
    b = cli._gateway(AssetClass.STOCK, None, True, j).broker
    assert isinstance(b, AlpacaPaperBroker) and b.server_stops is False
    assert isinstance(cli._gateway(AssetClass.STOCK, "paper", True, j).broker, PaperBroker)
