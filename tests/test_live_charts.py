"""GET /api/live: 24 h of 5-minute prices for the phone dashboard, cached, read-only."""
import json
import queue
import urllib.request
from datetime import datetime, timedelta, timezone

from tradebot.live import LiveCharts
from tradebot.models import Bar
from tradebot.webhook import WebhookServer

T0 = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)


def _bars(n=288, start=100.0):
    return [Bar(T0 + timedelta(minutes=5 * i), start, start + 1, start - 1, start + i * 0.01, 1.0) for i in range(n)]


def test_live_series_positions_first_with_live_last_price_and_cache():
    calls = {"bars": 0, "last": 0}

    def bars(sym):
        calls["bars"] += 1
        return _bars()

    def last(sym):
        calls["last"] += 1
        return 105.0
    now = [(T0 + timedelta(hours=24, minutes=2)).timestamp()]
    lc = LiveCharts(lambda: ["BTC-USD", "ETH-USD"], lambda: ["ETH-USD", "SOL-USD"],
                    crypto_bars=bars, crypto_last=last, clock=lambda: now[0])
    d = lc.get()
    assert [x["symbol"] for x in d["series"]] == ["ETH-USD", "SOL-USD", "BTC-USD"]   # positions first, no dupes
    s = d["series"][0]
    assert len(s["points"]) == 289 and s["points"][-1][1] == 105.0 and s["last"] == 105.0
    assert s["change_pct"] == 5.0          # first close 100.0, last 105.0
    now[0] += 10                     # same bar, last price still fresh: nothing refetched
    lc.get()
    assert calls == {"bars": 3, "last": 3}
    now[0] += 20                     # last price stale (15 s), bar not yet closed
    lc.get()
    assert calls == {"bars": 3, "last": 6}
    now[0] += 300                    # next 5-minute bar: bars refetched
    lc.get()
    assert calls["bars"] == 6


def test_live_keeps_old_bars_and_reports_errors():
    ok = [True]

    def bars(sym):
        if not ok[0]:
            raise OSError("429 too many requests")
        return _bars(10)
    now = [T0.timestamp()]
    lc = LiveCharts(lambda: ["BTC-USD"], lambda: [], crypto_bars=bars, crypto_last=lambda s: float("nan"),
                    clock=lambda: now[0])
    assert len(lc.get()["series"][0]["points"]) == 10
    ok[0] = False
    now[0] += 600
    s = lc.get()["series"][0]
    assert len(s["points"]) == 10 and "429" in s["error"]


def test_api_live_endpoint_is_get_only_and_open():
    srv = WebhookServer("127.0.0.1", 0, "s" * 20, queue.Queue(), lambda: {"ok": True},
                        log_fn=lambda m: None, live_fn=lambda: {"series": [{"symbol": "BTC-USD"}]})
    srv.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/api/live", timeout=5) as r:
            assert r.status == 200 and json.loads(r.read())["series"][0]["symbol"] == "BTC-USD"
            assert r.headers["Cache-Control"] == "no-store"
    finally:
        srv.stop()


def test_dashboard_page_has_live_section():
    from tradebot.dashboard import page_html
    html = page_html()
    assert 'id="live"' in html and "/api/live" in html and "function drawLive" in html


def test_page_has_the_tradingview_charts_tab():
    from tradebot.dashboard import page_html
    html = page_html()
    assert 'id="t-charts"' in html and 'id="tvBox"' in html
    assert "s.tradingview.com/widgetembed/" in html and "COINBASE:" in html
    # chart constants are declared before the first tab() call (opening /#charts used to crash)
    assert html.index("const TV_STOCKS") < html.index("tab(location.hash.slice(1))")
