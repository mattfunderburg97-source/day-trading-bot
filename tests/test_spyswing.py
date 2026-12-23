from datetime import date, datetime, timedelta, timezone

from helpers import bar
from tradebot.brokers import PaperBroker
from tradebot.config import RiskConfig
from tradebot.gateway import OrderGateway
from tradebot.journal import Journal
from tradebot.models import AssetClass
from tradebot.risk import RiskManager
from tradebot.setups.spy_swing import entry_idea, exit_reason, rsi2
from tradebot.spyswing import DailyBars, SpySwingTrader

UTC = timezone.utc


class NoNews:
    def summary(self, *_a, **_k):
        return "news: none (test)"


def ts(day: int, h: int, m: int) -> datetime:          # December 2026, ET = UTC-5
    return datetime(2026, 12, day, h + 5, m, tzinfo=UTC)


def history(n=220, last=(600.0, 590.0)):
    """n completed days, rising from 500 to ~600, then two down days."""
    rows, d = [], date(2026, 1, 2)
    for i in range(n):
        c = 500 + i * 0.5
        rows.append((d, c + 2, c - 2, c))
        d += timedelta(days=1)
    for c in last:
        rows.append((d, c + 3, c - 3, c))
        d += timedelta(days=1)
    return rows


def gw():
    return OrderGateway("spyswing", AssetClass.STOCK, PaperBroker(), Journal(":memory:"), 100_000.0,
                        RiskManager(RiskConfig.spyswing()))


def test_rules():
    assert rsi2([100, 99, 98]) == 0 and rsi2([100, 101, 102]) == 100
    rows = history()
    c, h, l = [r[3] for r in rows], [r[1] for r in rows], [r[2] for r in rows]
    idea = entry_idea(c, h, l, 585.0)
    assert idea.passed and idea.stop < 585.0
    assert not entry_idea(c, h, l, 700.0).passed             # no dip
    assert exit_reason(c, 620.0, 1) and exit_reason(c, 580.0, 10) and not exit_reason(c, 580.0, 3)


def test_autopilot_buys_near_the_close_holds_overnight_and_sells_on_the_bounce():
    g = gw()
    rows = history()
    t = SpySwingTrader(g, daily=DailyBars(fetch=lambda: rows), log=lambda *_: None, news=NoNews())
    # 15:45 bar: too early, nothing happens
    assert not t.step(ts(21, 15, 50), [bar(ts(21, 15, 45), 586, 587, 585, 586)])
    out = t.step(ts(21, 15, 55), [bar(ts(21, 15, 50), 586, 586, 584, 585)])
    trades = g.journal.open_trades("spyswing")
    assert len(trades) == 1 and trades[0]["target1"] is None, out    # swing: no target
    # next morning: no 15:55 flatten happened, still open; a bar above the stop keeps it open
    t.step(ts(22, 10, 5), [bar(ts(22, 10, 0), 586, 588, 584, 587)])
    assert g.journal.open_trades("spyswing")
    # next day 15:55: price above the 5-day average -> sold
    t.step(ts(22, 15, 55), [bar(ts(22, 15, 50), 605, 606, 604, 605)])
    assert not g.journal.open_trades("spyswing")
    assert g.journal.closed_trades("spyswing")[0]["pnl"] > 0


def test_safety_stop_and_risk_window():
    g = gw()
    t = SpySwingTrader(g, daily=DailyBars(fetch=lambda: history()), log=lambda *_: None, news=NoNews())
    t.step(ts(21, 15, 55), [bar(ts(21, 15, 50), 586, 586, 584, 585)])
    stop = g.journal.open_trades("spyswing")[0]["stop"]
    t.step(ts(22, 11, 5), [bar(ts(22, 11, 0), stop + 1, stop + 1, stop - 1, stop)])
    assert not g.journal.open_trades("spyswing")
    # the risk gate refuses this setup outside 15:50-15:58 ET
    from tradebot.models import Signal
    d = g.check(Signal("SPY", AssetClass.STOCK, "S: RSI(2) pullback", 585.0, 560.0), ts(23, 11, 0))
    assert not d.approved and any("15:50" in r for r in d.reasons)


def test_news_is_context_only_and_never_raises():
    from tradebot.news import News
    now = datetime(2026, 12, 22, 20, 0, tzinfo=UTC)
    raw = [{"providerPublishTime": int((now - timedelta(hours=1)).timestamp()), "publisher": "Wire",
            "title": "Stocks slip as PCE inflation data looms"},
           {"providerPublishTime": int((now - timedelta(hours=3)).timestamp()), "publisher": "Blog",
            "title": "Five ways to save"},
           {"providerPublishTime": int((now - timedelta(days=3)).timestamp()), "publisher": "Old", "title": "old"}]
    n = News(fetch=lambda s, c: raw)
    hs = n.headlines("SPY", now=now)
    assert [h.publisher for h in hs] == ["Wire", "Blog"] and hs[0].big_event and not hs[1].big_event
    assert "1 about market-moving events" in n.summary("SPY", now=now)

    def boom(s, c):
        raise OSError("offline")
    assert News(fetch=boom).headlines("SPY", now=now) == []
    assert "no headlines" in News(fetch=boom).summary("SPY", now=now)


def test_trade_alerts_carry_the_news():
    g = gw()
    sent = []
    g.alert = sent.append

    class SomeNews:
        def summary(self, *_a, **_k):
            return "news (last 24h, 1 headlines): Fed holds rates"
    t = SpySwingTrader(g, daily=DailyBars(fetch=lambda: history()), log=lambda *_: None, news=SomeNews())
    t.step(ts(21, 15, 55), [bar(ts(21, 15, 50), 586, 586, 584, 585)])
    assert any("bought" in m for m in sent) and any("Fed holds rates" in m for m in sent)


def test_run_forever_launches_the_spy_autopilots():
    import importlib.util
    import pathlib
    path = pathlib.Path(__file__).resolve().parents[1] / "deploy" / "run_forever.py"
    spec = importlib.util.spec_from_file_location("run_forever", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.autopilot_specs("spyswing | stocks SPY") == [["spyswing"], ["stocks", "SPY"]]
