"""Dashboard data, page serving, the kill button, and the replay command."""
import json
import queue
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from test_daemon import build  # noqa: E402

from tradebot.dashboard import page_html  # noqa: E402
from tradebot.replay import replay_snapshot  # noqa: E402
from tradebot.trend import HISTORY_DIR  # noqa: E402
from tradebot.webhook import WebhookServer  # noqa: E402

UTC = timezone.utc
SECRET = "s3cret-s3cret-s3cret"


def test_daemon_builds_dashboard_state_from_the_journal(tmp_path):
    d, _, _ = build(tmp_path)
    d.step(datetime(2026, 12, 15, 0, 6, tzinfo=UTC))
    s = d.dashboard_state()
    btc = next(x for x in s["sleeves"] if x["symbol"] == "BTC-USD")
    assert s["mode"] == "live" and btc["qty"] > 0 and btc["stop"] < btc["entry"]
    assert {a["account"] for a in s["accounts"]} == {"coinbase", "webull", "trend-crypto", "trend-stock"}
    assert s["trades"][0]["symbol"] == "BTC-USD" and s["equity"][-1]["value"] > 0
    json.dumps(s)   # must serialise for /api/state


def test_dashboard_kill_command_stops_every_account(tmp_path):
    d, _, _ = build(tmp_path)
    now = datetime(2026, 12, 15, 0, 6, tzinfo=UTC)
    d.step(now)
    d.commands.put(("kill", "test"))
    out = d.step(datetime(2026, 12, 15, 0, 7, tzinfo=UTC))
    assert any("KILL SWITCH" in x for x in out)
    for a in d.dashboard_state()["accounts"]:
        assert a["killed"] == "test" and a["blocks"]
    assert d.runners[0].open_trade("BTC-USD") is None      # flattened on its next price check


def test_page_embeds_data_safely():
    html = page_html(embedded={"mode": "replay", "x": "</script><script>alert(1)</script>"})
    assert "</script><script>alert(1)" not in html and 'id="embedded"' in html
    assert page_html().count('<script id="embedded" type="application/json">null</script>') == 1


def test_server_routes_and_kill_endpoint():
    sigs, cmds = queue.Queue(), queue.Queue()
    srv = WebhookServer("127.0.0.1", 0, SECRET, sigs, lambda: {"ok": True}, log_fn=lambda *_: None,
                        state_fn=lambda: {"mode": "live"}, page_fn=lambda: "<!DOCTYPE html>hi", commands=cmds)
    srv.start()
    op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    base = f"http://127.0.0.1:{srv.port}"

    def post(path, body):
        req = urllib.request.Request(base + path, data=json.dumps(body).encode(), method="POST")
        try:
            return op.open(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code
    try:
        assert op.open(base + "/", timeout=5).read().startswith(b"<!DOCTYPE html>")
        assert json.loads(op.open(base + "/api/state", timeout=5).read()) == {"mode": "live"}
        assert post("/api/kill", {"secret": "wrong"}) == 401 and cmds.empty()
        assert post("/api/kill", {"secret": SECRET, "reason": "tilted"}) == 202
        assert cmds.get_nowait() == ("kill", "tilted")
        for action in ("pause", "resume", "sync", "kill"):
            assert post("/api/command", {"secret": SECRET, "action": action, "reason": "r"}) == 202
            assert cmds.get_nowait() == (action, "r")
        assert post("/api/command", {"secret": SECRET, "action": "buy"}) == 400 and cmds.empty()
        assert post("/api/command", {"secret": "wrong", "action": "pause"}) == 401 and cmds.empty()
    finally:
        srv.stop()


def test_kill_endpoint_refuses_everything_without_a_secret():
    cmds = queue.Queue()
    srv = WebhookServer("127.0.0.1", 0, "", queue.Queue(), lambda: {}, log_fn=lambda *_: None, commands=cmds)
    srv.start()
    req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/api/kill", data=b'{"secret": ""}', method="POST")
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=5)
        assert e.value.code == 401 and cmds.empty()
    finally:
        srv.stop()


@pytest.mark.skipif(not (HISTORY_DIR / "SPY.csv").exists(), reason="no history")
def test_replay_runs_the_real_code_and_compares_to_buy_and_hold(tmp_path):
    s = replay_snapshot(tmp_path / "r.db", "2026-06-01", "2026-09-30")
    assert s["mode"] == "replay" and s["equity"][0]["date"] >= "2026-06-01"
    assert s["benchmark"][0]["value"] == pytest.approx(10_000, rel=1e-6)
    assert s["trend_start"] == 10_000 and len(s["sleeves"]) == 3
