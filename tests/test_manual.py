import json
import queue
from datetime import date, timedelta

from helpers import bar
from test_spyday import downtrend_with_pullback
from tradebot.brokers import PaperBroker
from tradebot.config import RiskConfig
from tradebot.gateway import OrderGateway
from tradebot.journal import Journal
from tradebot.manual import ACCOUNT, ManualDesk
from tradebot.models import AssetClass
from tradebot.risk import RiskManager
from tradebot.spyday import DailyCloses


def desk_with(bars_by_sym, sent=None):
    j = Journal(":memory:")
    gw = OrderGateway(ACCOUNT, AssetClass.STOCK, PaperBroker("manual-paper"), j, 25_000.0,
                      RiskManager(RiskConfig.manual()))
    down = lambda: [(date(2026, 11, d), 610.0) for d in range(1, 20)] + [(date(2026, 12, 7), 590.0)]  # noqa: E731
    sent = sent if sent is not None else []
    d = ManualDesk(gw, ["SPY", "QQQ"], bars_fn=lambda s, n: bars_by_sym[s](),
                   closes={"SPY": DailyCloses(fetch=down), "QQQ": DailyCloses(fetch=down)}, notify=sent.append)
    return d, gw, sent


def test_alerts_once_and_take_opens_a_paper_trade_with_guardrails():
    bars = downtrend_with_pullback()[:100]
    feed = {"SPY": lambda: bars, "QQQ": lambda: []}
    d, gw, sent = desk_with(feed)
    now = bars[-1].ts + timedelta(minutes=5, seconds=20)
    out = d.step(now)
    alerts = d.state(now)["alerts"]
    assert alerts and alerts[0]["side"] == "SELL" and alerts[0]["qty"] > 0, out
    assert any("Take or skip it" in m for m in sent)
    d._seen.clear(); d._next_fetch.clear()
    d.step(now + timedelta(seconds=30))                   # same bar again: no duplicate alert
    assert len(d.state(now)["alerts"]) == len(alerts)
    aid = alerts[0]["id"]
    msg = d.take(aid, now + timedelta(minutes=1))
    assert "opened" in msg, msg
    t = gw.journal.open_trades(ACCOUNT)[0]
    assert t["side"] == "SELL" and t["setup"].startswith("M: ") and t["stop"] > t["entry"]
    assert abs(t["risk_dollars"] - 100) < 5               # $100 risk
    assert "already taken" in d.take(aid, now + timedelta(minutes=2))
    st = d.state(now + timedelta(minutes=2))
    assert st["alerts"][0]["status"] == "taken" and st["open"][0]["id"] == t["id"]
    assert "closed" in d.close(t["id"], now + timedelta(minutes=3)) or not gw.journal.open_trades(ACCOUNT)
    assert not gw.journal.open_trades(ACCOUNT)


def test_expired_and_unknown_alerts_are_refused():
    bars = downtrend_with_pullback()[:100]
    d, gw, _ = desk_with({"SPY": lambda: bars, "QQQ": lambda: []})
    now = bars[-1].ts + timedelta(minutes=5, seconds=20)
    d.step(now)
    aid = d.state(now)["alerts"][0]["id"]
    assert "expired" in d.take(aid, now + timedelta(minutes=20))
    assert "no such alert" in d.take("SPY-0000-XX", now)
    assert not gw.journal.open_trades(ACCOUNT)


def test_scorecard_needs_enough_trades_and_flags_a_coin_flip():
    d, gw, _ = desk_with({"SPY": lambda: [], "QQQ": lambda: []})
    j = gw.journal
    t0 = downtrend_with_pullback()[0].ts
    for i in range(40):
        win = i % 2 == 0
        tid = j.open_trade(opened_at=t0, account=ACCOUNT, asset_class="stock", symbol="SPY", setup="M: B: VWAP pullback",
                           who="Matthew", mode="paper", entry=100.0, stop=99.0, target1=102.0, target2=102.0, qty=100,
                           risk_dollars=100.0, fees=0.0, side="BUY")
        gw._exit(tid, 100, 101.0 if win else 99.0, "test", t0 + timedelta(minutes=5))
    card = d.scorecard(t0 + timedelta(days=1))
    assert card["trades"] == 40 and abs(card["win_rate"] - 0.5) < 1e-9 and "coin flip" in card["verdict"]
    few = desk_with({"SPY": lambda: [], "QQQ": lambda: []})[0].scorecard()
    assert "too few" in few["verdict"]


def test_dashboard_take_command_reaches_the_desk():
    from tradebot.webhook import WebhookServer
    import urllib.request
    cmds = queue.Queue()
    srv = WebhookServer("127.0.0.1", 0, "s" * 20, queue.Queue(), lambda: {}, commands=cmds)
    srv.start()
    try:
        def post(body):
            req = urllib.request.Request(f"http://127.0.0.1:{srv.port}/api/command", data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
            try:
                return urllib.request.urlopen(req, timeout=5).status
            except urllib.error.HTTPError as e:
                return e.code
        assert post({"secret": "s" * 20, "action": "take", "arg": "SPY-1120-BS"}) == 202
        assert cmds.get_nowait() == ("take", "SPY-1120-BS")
        assert post({"secret": "s" * 20, "action": "take", "arg": "x; rm"}) == 400
        assert post({"secret": "wrong" * 5, "action": "take", "arg": "SPY-1"}) == 401
    finally:
        srv.stop()
