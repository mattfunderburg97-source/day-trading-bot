"""The tunnel-facing listener serves POST /webhook only: no dashboard, state, prices or controls."""
import json
import queue
import urllib.error
import urllib.request

from tradebot.webhook import WebhookServer

SECRET = "s" * 24


def _req(port, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data,
                               headers={"Content-Type": "application/json"} if data else {})
    try:
        with urllib.request.urlopen(r, timeout=5) as resp:
            return resp.status
    except urllib.error.HTTPError as e:
        return e.code


def test_public_listener_exposes_only_the_webhook():
    alerts = queue.Queue()
    srv = WebhookServer("127.0.0.1", 0, SECRET, alerts, lambda: {"ok": True}, log_fn=lambda m: None)
    srv.start()
    try:
        p = srv.port
        for path in ("/", "/dashboard", "/api/state", "/api/live"):
            assert _req(p, path) == 404, path
        assert _req(p, "/api/command", {"secret": SECRET, "action": "pause"}) == 404
        assert _req(p, "/api/kill", {"secret": SECRET}) == 404
        assert _req(p, "/webhook", {"secret": "wrong", "symbol": "BTC-USD"}) == 401
        assert alerts.empty()
    finally:
        srv.stop()


def test_tunnel_watch_announces_each_new_address(tmp_path):
    from tradebot.tunnel import announce, watch
    seen, sent = [], []
    lines = ["INF Requesting new quick Tunnel on trycloudflare.com...",
             "INF |  https://brave-lion-42.trycloudflare.com  |",
             "INF Registered tunnel connection",
             "INF |  https://brave-lion-42.trycloudflare.com  |",
             "INF |  https://calm-otter-7.trycloudflare.com  |"]
    last = watch(lines, seen.append, echo=lambda s: None)
    assert seen == ["https://brave-lion-42.trycloudflare.com", "https://calm-otter-7.trycloudflare.com"]
    assert last == "https://calm-otter-7.trycloudflare.com"
    f = tmp_path / "tunnel_url.txt"
    announce(last, sent.append, f)
    assert f.read_text().strip() == "https://calm-otter-7.trycloudflare.com/webhook"
    assert "https://calm-otter-7.trycloudflare.com/webhook" in sent[0]


def test_supervisor_adds_tunnel_only_when_asked(monkeypatch):
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location("run_forever", Path(__file__).parents[1] / "deploy" / "run_forever.py")
    rf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rf)
    monkeypatch.setattr(rf, "ROOT", Path("nonexistent-root"))   # no .env read
    monkeypatch.setenv("TRADEBOT_AUTOPILOTS", "")
    monkeypatch.setenv("TRADEBOT_TUNNEL", "")
    monkeypatch.delenv("CLOUD_URL", raising=False)
    assert [c.name for c in rf.build_children()] == ["daemon"]
    monkeypatch.setenv("TRADEBOT_TUNNEL", "quick")
    assert [c.name for c in rf.build_children()] == ["daemon", "tunnel"]


def test_tradingview_symbols_are_normalized():
    from tradebot.models import AssetClass
    from tradebot.webhook import normalize_symbol
    assert normalize_symbol("COINBASE:BTCUSD") == ("BTC-USD", AssetClass.CRYPTO)
    assert normalize_symbol("BYBIT:ETHUSDT") == ("ETH-USD", AssetClass.CRYPTO)
    assert normalize_symbol("ZEC-USD") == ("ZEC-USD", AssetClass.CRYPTO)      # was wrongly a stock before
    assert normalize_symbol("hype-usdt") == ("HYPE-USD", AssetClass.CRYPTO)
    assert normalize_symbol("NASDAQ:AAPL") == ("AAPL", AssetClass.STOCK)
    assert normalize_symbol("SPY") == ("SPY", AssetClass.STOCK)


def test_pine_order_payload_and_exit_alerts():
    import pytest
    from tradebot.webhook import Ignored, parse_alert
    sig, aid = parse_alert({"secret": SECRET, "order": {"id": "t1", "symbol": "COINBASE:SOLUSD",
                            "setup": "ema 20/50", "entry": 100, "stop": 97, "target": 106}}, SECRET)
    assert (sig.symbol, sig.setup, sig.target2, aid) == ("SOL-USD", "TV: ema 20/50", 106, "t1")
    with pytest.raises(Ignored):
        parse_alert({"secret": SECRET, "order": {"side": "sell", "symbol": "SOLUSD"}}, SECRET)
    with pytest.raises(PermissionError):
        parse_alert({"secret": "nope", "order": {"symbol": "SOL-USD"}}, SECRET)
