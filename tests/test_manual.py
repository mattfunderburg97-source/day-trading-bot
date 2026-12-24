import json
import queue
from datetime import date, datetime, timedelta, timezone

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
    assert abs(t["risk_dollars"] - 25) < 2                # $25 risk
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


def test_real_trades_are_a_separate_diary():
    from tradebot.webhook import clean_real_trade
    d, gw, _ = desk_with({"SPY": lambda: [], "QQQ": lambda: []})
    f = clean_real_trade({"symbol": "spy", "side": "SELL", "qty": "10", "entry": "600", "stop": "602.5",
                          "exit": "596", "fees": "0", "setup": "B: VWAP pullback", "mistake": "none",
                          "followed": True, "note": "nervous but stuck to it"})
    msg = d.log_real(f)
    assert "real trade #" in msg and "+40.00" in msg and "+1.60R" in msg, msg
    st = d.state()
    assert st["real"]["scorecard"]["trades"] == 1 and st["real"]["recent"][0]["note"] == "nervous but stuck to it"
    assert st["scorecard"]["trades"] == 0               # paper scorecard untouched
    assert not gw.journal.open_trades()                 # diary only: nothing open, no order
    assert gw.state(datetime.now(timezone.utc)).trades_today == 0             # real trades never use up paper limits
    for bad in ({"symbol": "SPY", "side": "BUY", "qty": 1, "entry": 600, "stop": 601, "exit": 600},   # stop above long
                {"symbol": "SPY;", "side": "BUY", "qty": 1, "entry": 600, "stop": 599, "exit": 600},
                {"symbol": "SPY", "side": "BUY", "qty": "x", "entry": 600, "stop": 599, "exit": 600},
                {"symbol": "SPY", "side": "BUY", "qty": 1, "entry": 600, "stop": 599, "exit": 600, "mistake": "bogus"}):
        try:
            clean_real_trade(bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass


def test_paper_goal_tracker_ignores_real_money(monkeypatch):
    from datetime import datetime, timezone
    from tradebot import dashboard
    d, gw, _ = desk_with({"SPY": lambda: [], "QQQ": lambda: []})
    d.log_real({"symbol": "SPY", "side": "BUY", "qty": 10, "entry": 600, "stop": 598, "exit": 610, "setup": "other"})
    monkeypatch.setattr(dashboard, "goal_settings", lambda: {"profit": 1000, "start": "2020-01-01", "days": 10000})
    g = dashboard.goal_progress(gw.journal, datetime.now(timezone.utc), [], [])
    assert g["closed"] == 0 and g["realized"] == 0


# --- game plan, Webull orders, warnings, end-of-day review -------------------------------------
from test_spyday import _session  # noqa: E402
from tradebot.manual import replay, webull_order  # noqa: E402
from tradebot.indicators import ET  # noqa: E402


def test_webull_order_text_for_long_and_short():
    long_ = webull_order("SPY", "BUY", 12, 600.0, 598.0, 604.0)
    assert "Buy 12 SPY" in long_ and "Sell 12 @ 598.00" in long_ and "604.00" in long_
    short = webull_order("QQQ", "SELL", 8, 520.0, 522.0, 516.0)
    assert "margin account" in short and "cash account can't short" in short
    assert "skip" in webull_order("SPY", "BUY", 0, 600.0, 598.0, 604.0)


def test_replay_stop_first_target_and_flatten():
    day = _session(9, 600.0, lambda i: 600.0)
    a = {"side": "BUY", "entry": 600.0, "stop": 599.0, "target": 602.0, "ts": day[10].ts.isoformat()}
    assert replay(a, day, "15:55") == {"outcome": "flat at 15:55", "r": 0.0}
    up = _session(9, 600.0, lambda i: 600.0 + (0.5 * (i - 12) if i > 12 else 0))
    assert replay(a, up, "15:55")["outcome"] == "target"
    down = _session(9, 600.0, lambda i: 600.0 - (0.5 * (i - 12) if i > 12 else 0))
    assert replay(a, down, "15:55") == {"outcome": "stop", "r": -1.0}
    wide = list(day)                                  # one bar touches both: count the stop
    b = wide[14]
    wide[14] = type(b)(b.ts, 600.0, 603.0, 598.0, 600.0, 1000.0)
    assert replay(a, wide, "15:55")["outcome"] == "stop"
    short = dict(a, side="SELL", stop=601.0, target=598.0)
    assert replay(short, down, "15:55")["outcome"] == "target"


class FakeNews:
    def __init__(self, titles):
        from tradebot.news import Headline
        from datetime import datetime as _d, timezone as _tz
        self.items = [Headline(_d(2026, 12, 9, 12, tzinfo=_tz.utc), "Reuters", t) for t in titles]

    def headlines(self, *a, **k):
        return self.items


def test_morning_plan_once_with_levels_and_big_news_warning():
    hist = _session(7, 600.0, lambda i: 600.0 + 0.05 * i) + _session(8, 604.0, lambda i: 604.0 - 0.02 * i)
    d, gw, sent = desk_with({"SPY": lambda: hist, "QQQ": lambda: hist})
    d._news = FakeNews(["Fed meeting today: Powell to speak", "Stocks drift"])
    from datetime import datetime as _d
    now = _d(2026, 12, 9, 9, 16, tzinfo=ET)            # Wednesday 9:16 ET
    out = d.step(now)
    assert "manual: morning game plan sent" in out
    plan = d.state(now)["plan"]
    assert plan["levels"]["SPY"]["y_close"] == round(hist[-1].close, 2) and plan["big_news"]
    assert any("Game plan" in m and "SPY: yesterday H" in m and "Big-news day" in m for m in sent)
    assert any("Big-news day" in w for w in d.state(now)["warnings"])
    n = len(sent)
    d.step(now + timedelta(minutes=5))
    assert len(sent) == n                              # once a day


def test_choppy_day_warning():
    prior = [_session(dd, 600.0, lambda i: 600.0 + 0.1 * i) for dd in (3, 4, 7, 8)]   # ~$8 days
    chop = _session(9, 600.0, lambda i: 600.0 + (0.4 if i % 2 else -0.4))            # flips across VWAP
    bars = [b for s_ in prior for b in s_] + chop[:14]
    d, gw, sent = desk_with({"SPY": lambda: bars, "QQQ": lambda: []})
    now = chop[13].ts + timedelta(minutes=6)
    assert d._chop_check("SPY", bars, now) == ["manual: choppy-day warning for SPY"]
    assert any("SPY is choppy" in m for m in sent)
    assert d._chop_check("SPY", bars, now + timedelta(minutes=5)) == []           # once a day
    trend = [b for s_ in prior for b in s_] + _session(9, 600.0, lambda i: 600.0 + 0.3 * i)[:14]
    d2, _, _ = desk_with({"SPY": lambda: trend, "QQQ": lambda: []})
    assert d2._chop_check("SPY", trend, now) == []


def test_end_of_day_review_replays_alerts_and_counts_real_trades():
    bars = downtrend_with_pullback()
    upto = bars[:100]
    d, gw, sent = desk_with({"SPY": lambda: upto, "QQQ": lambda: []})
    now = upto[-1].ts + timedelta(minutes=5, seconds=20)
    d.step(now)
    assert d.state(now)["alerts"][0]["order"].startswith("Webull: SHORT")
    d.bars_fn = lambda s, n: bars if s == "SPY" else []
    d._bars_today.clear()
    d.log_real({"symbol": "SPY", "side": "BUY", "qty": 5, "entry": 600, "stop": 599, "exit": 599.5,
                "setup": "other", "followed": False, "mistake": "chased"}, now)
    close = bars[-1].ts.astimezone(ET).replace(hour=16, minute=16)
    out = d.step(close)
    assert "manual: end-of-day review sent" in out, out
    rv = d.state(close)["review"]
    assert rv["alerts"] and rv["alerts"][0]["outcome"] and rv["real"] == {"trades": 1, "pnl": -2.5, "broke_rules": 1}
    assert any("End-of-day review" in m and "broke your rules" in m for m in sent)
    n = len(sent)
    d.step(close + timedelta(minutes=10))
    assert len(sent) == n


def test_online_dashboard_can_log_a_real_trade():
    import hashlib
    import hmac as _hmac
    import time as _t
    from tradebot.cloudsync import verify_command
    from tradebot.webhook import clean_real_trade
    trade = {"symbol": "SPY", "side": "BUY", "qty": "5", "entry": "600", "stop": "599", "exit": "601", "setup": "other"}
    now = int(_t.time() * 1000)
    payload = json.dumps({"action": "log", "arg": trade, "reason": "log from the dashboard (online)", "ts": now, "nonce": "n1"})
    sig = _hmac.new(b"s" * 20, payload.encode(), hashlib.sha256).hexdigest()
    status, body = verify_command({"payload": payload, "sig": sig, "nonce": "n1"}, "s" * 20, now, {})
    assert status == 202 and clean_real_trade(body["arg"])["qty"] == 5.0
