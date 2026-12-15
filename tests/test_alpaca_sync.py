"""Alpaca read-only integrations (fakes shaped like Alpaca's documented responses) + pause/resume."""
import sys
from datetime import date, datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_daemon import build  # noqa: E402

from tradebot.alpaca import AlpacaClient, AlpacaMarketData, AlpacaSync, norm_symbol, reconcile  # noqa: E402
from tradebot.brokers.base import BrokerSafetyError  # noqa: E402
from tradebot.journal import Journal  # noqa: E402
from tradebot.models import AssetClass  # noqa: E402

UTC = timezone.utc


class Fake:
    def __init__(self, positions=None, calendar=None, fail=False):
        self.calls = []
        self.pos = positions or []
        self.cal = calendar
        self.fail = fail

    def __call__(self, host, path, params=None):
        self.calls.append((host, path, params))
        if self.fail:
            raise RuntimeError("HTTP 401 unauthorized")
        if path == "/v2/account":
            return {"status": "ACTIVE", "equity": "100000", "cash": "100000", "buying_power": "200000",
                    "trading_blocked": False, "crypto_status": "ACTIVE"}
        if path == "/v2/positions":
            return self.pos
        if path == "/v2/clock":
            return {"is_open": False, "next_open": "2026-12-15T09:30:00-05:00"}
        if path == "/v2/calendar":
            return self.cal if self.cal is not None else []
        if path.endswith("/bars"):
            if "page_token" not in params:
                return {"bars": [{"t": "2026-12-10T05:00:00Z", "c": 700.5}], "next_page_token": "p2"}
            return {"bars": [{"t": "2026-12-11T05:00:00Z", "c": 705.29}], "next_page_token": None}
        if path.endswith("/trades/latest"):
            return {"symbol": "SPY", "trade": {"p": 706.1}}
        raise AssertionError(path)


def test_client_is_paper_only_and_needs_keys():
    with pytest.raises(BrokerSafetyError):
        AlpacaClient(request=Fake(), base_url="https://api.alpaca.markets")
    with pytest.raises(BrokerSafetyError):
        AlpacaClient(key_id="", secret="")


def test_stock_bars_follow_pages_and_use_et_dates():
    c = AlpacaClient(request=Fake())
    assert c.stock_daily_closes("SPY") == [("2026-12-10", 700.5), ("2026-12-11", 705.29)]
    assert c.stock_latest_price("SPY") == 706.1


def test_market_data_routes_stocks_to_alpaca_and_crypto_elsewhere():
    class Crypto:
        def bars(self, *a):
            from tradebot.models import Bar
            return [Bar(datetime(2026, 12, 14, tzinfo=UTC), 1, 1, 1, 45702.56, 0)]

        def last_price(self, s):
            return 45000.0
    md = AlpacaMarketData(AlpacaClient(request=Fake()), crypto=Crypto())
    assert md.quote("SPY", AssetClass.STOCK) == 706.1 and md.quote("BTC-USD", AssetClass.CRYPTO) == 45000.0
    assert md.daily_closes("BTC-USD", AssetClass.CRYPTO) == [("2026-12-14", 45702.56)]


def _journal_with(tmp_path, rows):
    j = Journal(tmp_path / "j.db")
    for acct, sym, qty in rows:
        j.open_trade(opened_at=datetime(2026, 12, 1, tzinfo=UTC), account=acct, asset_class="crypto", symbol=sym,
                     setup="D: Daily trend", who="t", mode="paper", entry=1.0, stop=0.5, qty=qty, risk_dollars=1)
    return j


def test_reconcile_matches_symbols_across_formats_and_flags_mismatches(tmp_path):
    j = _journal_with(tmp_path, [("trend-crypto", "BTC-USD", 0.5), ("trend-stock", "SPY", 10)])
    rec = {r["symbol"]: r for r in reconcile(j, ["trend-crypto", "trend-stock"],
                                             [{"symbol": "BTCUSD", "qty": "0.4985"}, {"symbol": "SPY", "qty": "9"},
                                              {"symbol": "AAPL", "qty": "3"}])}
    assert rec["BTCUSD"]["ok"]                      # within 1%: Alpaca takes crypto fees in coins
    assert not rec["SPY"]["ok"] and not rec["AAPL"]["ok"]
    assert norm_symbol("BTC/USD") == norm_symbol("btc-usd") == "BTCUSD"


def test_sync_reports_mismatch_calendar_and_failures(tmp_path):
    j = _journal_with(tmp_path, [("trend-crypto", "BTC-USD", 0.5)])
    t = [0.0]
    cal = [{"date": "2026-12-15", "open": "09:30", "close": "16:00"},
           {"date": "2026-12-24", "open": "09:30", "close": "13:00"}]
    s = AlpacaSync(AlpacaClient(request=Fake(positions=[], calendar=cal)), j, ["trend-crypto"], clock=lambda: t[0])
    probs = s.run(datetime(2026, 12, 15, 12, tzinfo=UTC))
    assert any("position mismatch BTCUSD" in p for p in probs)
    # Alpaca's calendar (2 days only, in this fake) disagrees with ours on every other trading day
    assert any("calendar differs" in p for p in probs) and s.state["account"]["status"] == "ACTIVE"
    assert not s.due()
    t[0] = 301
    assert s.due()
    bad = AlpacaSync(AlpacaClient(request=Fake(fail=True)), j, ["trend-crypto"])
    assert "Alpaca check failed" in bad.run(datetime(2026, 12, 15, tzinfo=UTC))[0] and bad.state["error"]


def test_calendar_check_agrees_with_a_correct_calendar(tmp_path):
    from datetime import timedelta
    from tradebot.market_hours import is_trading_day, stock_close_time
    start = date(2026, 11, 20)
    cal = []
    d = start
    while d <= start + timedelta(days=60):
        if is_trading_day(d):
            cal.append({"date": d.isoformat(), "open": "09:30", "close": stock_close_time(d).strftime("%H:%M")})
        d += timedelta(days=1)
    s = AlpacaSync(AlpacaClient(request=Fake(calendar=cal)), Journal(tmp_path / "j.db"), [])
    assert s.check_calendar(start) == []      # Thanksgiving, Black Friday 1pm, Christmas Eve 1pm all agree


def test_pause_stops_new_trades_but_not_stops_and_survives_restart(tmp_path):
    d, m, sent = build(tmp_path)
    t0 = datetime(2026, 12, 15, 0, 6, tzinfo=UTC)
    d.step(t0)                                               # enters BTC
    d.commands.put(("pause", "going to bed"))
    d.step(datetime(2026, 12, 15, 0, 7, tzinfo=UTC))
    assert d.paused() == "going to bed" and d.dashboard_state()["paused"] == "going to bed"
    # no decisions while paused, alerts ignored
    from tradebot.models import Signal
    d.alerts.put(Signal("BTC-USD", AssetClass.CRYPTO, "TV: x", 100, 95, target2=115))
    out = d.step(datetime(2026, 12, 16, 0, 6, tzinfo=UTC))
    assert any("ignored, bot is paused" in x for x in out) and not any("2026-12-15:" in x for x in out)
    # stops still work while paused
    m.quotes["BTC-USD"] = 100.0
    for i in range(4):
        d.step(datetime(2026, 12, 16, 1, i, tzinfo=UTC))
    assert d.runners[0].open_trade("BTC-USD") is None
    # a restarted daemon on the same journal is still paused
    d2, _, _ = build(tmp_path)
    assert d2.paused() == "going to bed"
    d2.commands.put(("resume", "morning"))
    d2.step(datetime(2026, 12, 16, 8, tzinfo=UTC))
    assert d2.paused() is None
