"""The 24/7 daemon with a fake market: decisions, stale data, failures, alerts, heartbeat."""
import json
import queue
from datetime import datetime, timedelta, timezone

from tradebot.brokers import PaperBroker
from tradebot.daemon import Daemon, DailyHistory
from tradebot.gateway import OrderGateway
from tradebot.indicators import ET
from tradebot.journal import Journal
from tradebot.models import AssetClass, Signal
from tradebot.notify import Notifier
from tradebot.risk import RiskManager, TrendRiskManager
from tradebot.trend import TrendRunner, TrendSleeve

UTC = timezone.utc
CRYPTO, STOCK = AssetClass.CRYPTO, AssetClass.STOCK


def days(end: str, n: int, start_price=100.0, step=1.0):
    d0 = datetime.fromisoformat(end) - timedelta(days=n - 1)
    return [((d0 + timedelta(days=i)).date().isoformat(), start_price + step * i) for i in range(n)]


class FakeMarket:
    def __init__(self):
        self.closes = {"BTC-USD": days("2026-12-14", 150), "SPY": days("2026-12-08", 150, 500)}
        self.quotes = {"BTC-USD": 249.0, "SPY": 649.0}
        self.fail = False
        self.calls = 0

    def daily_closes(self, symbol, asset_class):
        self.calls += 1
        if self.fail:
            raise OSError("network down")
        return list(self.closes[symbol])

    def quote(self, symbol, asset_class):
        if self.fail:
            raise OSError("network down")
        return self.quotes[symbol]


def build(tmp_path, market=None):
    j = Journal(tmp_path / "j.db")
    market = market or FakeMarket()
    sent = []
    notifier = Notifier("https://example.invalid", min_repeat_seconds=0, sender=sent.append)
    crypto = OrderGateway("trend-crypto", CRYPTO, PaperBroker("p"), j, 4000, TrendRiskManager())
    stock = OrderGateway("trend-stock", STOCK, PaperBroker("p"), j, 6000, TrendRiskManager())
    runners = [TrendRunner(crypto, [TrendSleeve("BTC-USD", CRYPTO, "trend_sma", {"n": 100}, 1.0)]),
               TrendRunner(stock, [TrendSleeve("SPY", STOCK, "trend_sma", {"n": 100}, 1.0)])]
    day = {CRYPTO: OrderGateway("coinbase", CRYPTO, PaperBroker("p"), j, 3000, RiskManager()),
           STOCK: OrderGateway("webull", STOCK, PaperBroker("p"), j, 10000, RiskManager())}
    d = Daemon(day, runners, market, notifier, history=DailyHistory(market, history_dir=None, retry_seconds=0),
               alerts=queue.Queue(), heartbeat_path=tmp_path / "hb.json", log=lambda *_: None)
    return d, market, sent


def test_crypto_decides_once_per_utc_day_after_0005(tmp_path):
    d, m, _ = build(tmp_path)
    assert not any("BTC" in x for x in d.step(datetime(2026, 12, 15, 0, 3, tzinfo=UTC)))
    out = d.step(datetime(2026, 12, 15, 0, 6, tzinfo=UTC))
    assert any("BTC-USD 2026-12-14" in x and "PASS" in x for x in out)
    assert not any("2026-12-14" in x for x in d.step(datetime(2026, 12, 15, 0, 7, tzinfo=UTC)))
    t = d.runners[0].open_trade("BTC-USD")
    assert t["entry"] == m.closes["BTC-USD"][-1][1]          # filled at the completed daily close


def test_stale_crypto_candle_waits_and_alerts(tmp_path):
    d, m, sent = build(tmp_path)
    m.closes["BTC-USD"] = days("2026-12-13", 150)             # exchange hasn't published Dec 14 yet
    out = d.step(datetime(2026, 12, 15, 0, 6, tzinfo=UTC))
    assert not any("PASS" in x for x in out) and any("not available yet" in s for s in sent)
    m.closes["BTC-USD"] = days("2026-12-14", 150)             # it arrives
    assert any("PASS" in x for x in d.step(datetime(2026, 12, 15, 0, 7, tzinfo=UTC)))


def test_stock_decides_before_close_with_live_quote(tmp_path):
    d, m, _ = build(tmp_path)
    wed = datetime(2026, 12, 9, 15, 51, tzinfo=ET)
    out = d.step(wed)
    assert any("SPY 2026-12-09" in x and "PASS" in x for x in out)
    assert d.runners[1].open_trade("SPY")["entry"] == 649.0
    assert not any("SPY" in x for x in d.step(datetime(2026, 12, 12, 15, 51, tzinfo=ET)))   # Saturday


def test_network_failure_never_crashes_and_retries(tmp_path):
    d, m, sent = build(tmp_path)
    m.fail = True
    out = d.step(datetime(2026, 12, 15, 0, 6, tzinfo=UTC))      # must not raise
    assert out == [] and d.errors >= 1 and sent
    m.fail = False
    assert any("PASS" in x for x in d.step(datetime(2026, 12, 15, 0, 8, tzinfo=UTC)))


def test_bad_quote_is_held_back_by_price_guard(tmp_path):
    d, m, sent = build(tmp_path)
    d.step(datetime(2026, 12, 15, 0, 6, tzinfo=UTC))           # enters BTC at 249
    m.quotes["BTC-USD"] = 249.0
    d.step(datetime(2026, 12, 15, 0, 7, tzinfo=UTC))
    m.quotes["BTC-USD"] = 1.0                                   # bad print far below the stop
    d.step(datetime(2026, 12, 15, 0, 8, tzinfo=UTC))
    assert d.runners[0].open_trade("BTC-USD") is not None       # not stopped out by a bad tick
    assert any("held for confirmation" in s for s in sent)


def test_real_crash_hits_trend_stop(tmp_path):
    d, m, _ = build(tmp_path)
    d.step(datetime(2026, 12, 15, 0, 6, tzinfo=UTC))
    m.quotes["BTC-USD"] = 150.0                                 # below the 25% stop (186.75), sustained
    for i in range(4):
        d.step(datetime(2026, 12, 15, 1, i, tzinfo=UTC))
    assert d.runners[0].open_trade("BTC-USD") is None
    assert d.runners[0].gw.journal.closed_trades("trend-crypto")[0]["exit_price"] == 150.0


def test_tradingview_alert_goes_through_rulebook_risk(tmp_path):
    d, _, sent = build(tmp_path)
    tue = datetime(2026, 12, 8, 10, 30, tzinfo=ET)
    d.alerts.put(Signal("BTC-USD", CRYPTO, "TV: test", 100.0, 95.0, target2=115.0))
    d.alerts.put(Signal("ETH-USD", CRYPTO, "TV: bad", 100.0, 98.0, target2=101.0))   # below 2R
    out = [x for x in d.step(tue) if x.startswith("alert")]
    assert "PASS" in out[0] and "BLOCK" in out[1]
    assert d.day_gateways[CRYPTO].journal.open_trades("coinbase")[0]["who"] == "TradingView alert"
    assert any("BLOCK" in s for s in sent)


def test_heartbeat_file_is_written(tmp_path):
    d, _, _ = build(tmp_path)
    d.step(datetime(2026, 12, 15, 0, 6, tzinfo=UTC))
    hb = json.loads((tmp_path / "hb.json").read_text())
    assert hb["ok"] and hb["last_step"].startswith("2026-12-15") and hb["trend_positions"]["trend-crypto"] == ["BTC-USD"]


def test_health_snapshot_is_safe_from_another_thread(tmp_path):
    """/health runs on the webhook's thread; it must never touch the journal's sqlite connection."""
    import threading
    d, _, _ = build(tmp_path)
    d.step(datetime(2026, 12, 15, 0, 6, tzinfo=UTC))
    got = []
    t = threading.Thread(target=lambda: got.append(d.snapshot()))
    t.start()
    t.join()
    assert got[0]["trend_positions"]["trend-crypto"] == ["BTC-USD"]


def test_trend_strategy_can_be_switched_off(tmp_path, monkeypatch):
    from tradebot.cli import _trend_runners
    from tradebot.journal import Journal
    j = Journal(tmp_path / "j.db")
    monkeypatch.setenv("TRADEBOT_TREND", "off")
    assert _trend_runners(j, broker_name="paper") == []
    monkeypatch.setenv("TRADEBOT_TREND", "on")
    assert {r.gw.account for r in _trend_runners(j, broker_name="paper")} == {"trend-crypto", "trend-stock"}
