from datetime import date, timedelta

import pytest

from helpers import bar, et
from tradebot import candles
from tradebot.brokers import PaperBroker
from tradebot.config import RiskConfig
from tradebot.gateway import OrderGateway
from tradebot.journal import Journal
from tradebot.models import AssetClass, Signal
from tradebot.risk import RiskManager
from tradebot.setups.spy_day import LONG, SHORT, DayParams, build_context, scan
from tradebot.spyday import DailyCloses, SpyDayTrader


# --- candlesticks -------------------------------------------------------------
def test_engulfing_hammer_star_strong_close():
    t = et(10, 0)
    assert candles.bullish_engulfing([bar(t, 10, 10.1, 9.7, 9.8), bar(t, 9.75, 10.3, 9.7, 10.2)])
    assert candles.bearish_engulfing([bar(t, 9.8, 10.1, 9.7, 10.0), bar(t, 10.05, 10.1, 9.6, 9.7)])
    assert candles.hammer([bar(t, 10.0, 10.05, 9.5, 10.04)])
    assert not candles.hammer([bar(t, 10.0, 10.5, 9.95, 10.04)])
    assert candles.shooting_star([bar(t, 10.0, 10.5, 9.96, 9.97)])
    assert candles.strong_bull_close([bar(t, 10.0, 10.52, 9.98, 10.5)])
    assert candles.bullish_signal([bar(t, 10.0, 10.52, 9.98, 10.5)]) == "strong green close"
    assert candles.bullish_signal([bar(t, 10.0, 10.52, 9.98, 10.5)], reversal_only=True) is None
    assert candles.doji(bar(t, 10.0, 10.5, 9.5, 10.01))


# --- risk: shorts, dollar limits ----------------------------------------------
def spy_sig(side="SELL", entry=600.0, stop=601.0, target=598.0):
    return Signal("SPY", AssetClass.STOCK, "B: VWAP pullback", entry, stop, target2=target, side=side,
                  single_target=True)


def spy_gw(cap=100_000.0):
    j = Journal(":memory:")
    cfg = RiskConfig.spyday(max_position_dollars=cap)
    return OrderGateway("spyday", AssetClass.STOCK, PaperBroker(), j, 100_000.0, RiskManager(cfg))


def test_long_only_profiles_still_block_shorts():
    from tradebot.risk import AccountState
    s = AccountState("webull", AssetClass.STOCK, 10_000, 10_000, 10_000, 10_000)
    d = RiskManager(RiskConfig()).evaluate(spy_sig(), s, et(10, 0))
    assert not d.approved and any("shorts are off" in r for r in d.reasons)


def test_short_sized_from_250_dollars_and_stop_must_be_above():
    g = spy_gw()
    d = g.check(spy_sig(), et(10, 0))
    assert d.approved, d.reasons
    assert d.plan.quantity == 166          # $250 / ($1.00 risk + 0 fees), capped by $100k / $600
    bad = g.check(spy_sig(stop=599.0), et(10, 0))
    assert not bad.approved and any("above entry" in r for r in bad.reasons)
    short_target = g.check(spy_sig(target=599.5), et(10, 0))
    assert not short_target.approved and any("below 1R" in r for r in short_target.reasons)


def test_default_cap_is_200k_so_tight_stops_risk_the_full_250():
    assert RiskConfig.spyday().max_position_dollars == 200_000
    g = spy_gw(cap=RiskConfig.spyday().max_position_dollars)
    d = g.check(spy_sig(entry=600.0, stop=600.75, target=598.5), et(10, 0))
    assert d.approved and d.plan.quantity == 333 and d.plan.risk_dollars == pytest.approx(249.75)
    tight = g.check(spy_sig(entry=600.0, stop=600.5, target=599.0), et(10, 0))
    assert tight.plan.quantity == 333   # 500 shares would be $300k: capped at $200k


def test_position_capped_at_100k_without_leverage():
    g = spy_gw()
    d = g.check(spy_sig(entry=600.0, stop=600.6, target=598.8), et(10, 0))
    assert d.approved and d.plan.quantity == 166   # 250/0.6 = 416 shares would be $250k


def test_short_lifecycle_target_profit_and_pnl_sign():
    g = spy_gw()
    t0 = et(10, 0)
    assert g.submit(spy_sig(), t0).approved
    (t,) = g.journal.open_trades()
    assert t["side"] == "SELL" and t["target1"] == t["target2"] == 598.0   # single target, no partial
    g.on_bar("SPY", bar(t0, 600, 600.5, 599.2, 599.4), t0 + timedelta(minutes=5))
    assert g.journal.get(t["id"])["status"] == "open"
    acts = g.on_bar("SPY", bar(t0 + timedelta(minutes=5), 599.4, 599.5, 597.9, 598.1), t0 + timedelta(minutes=10))
    assert any("bought back" in a and "final target" in a for a in acts)
    t = g.journal.get(t["id"])
    assert t["status"] == "closed" and t["pnl"] == pytest.approx(166 * 2.0)
    assert t["r_multiple"] == pytest.approx(2.0)


def test_short_stop_out_and_stop_never_widens():
    g = spy_gw()
    t0 = et(10, 0)
    g.submit(spy_sig(), t0)
    (t,) = g.journal.open_trades()
    from tradebot.brokers import BrokerSafetyError
    with pytest.raises(BrokerSafetyError):
        g.move_stop(t["id"], 601.5, t0)            # higher stop on a short = wider
    g.move_stop(t["id"], 600.8, t0)                # tighter is fine
    g.on_bar("SPY", bar(t0, 600, 600.9, 599.9, 600.7), t0 + timedelta(minutes=5))
    t = g.journal.get(t["id"])
    assert t["status"] == "closed" and t["pnl"] == pytest.approx(-166 * 0.8)


def test_daily_goal_and_daily_loss_stop_the_day():
    g = spy_gw()
    t0 = et(10, 0)
    g.submit(spy_sig(entry=600, stop=601, target=597), t0)   # 3R = +$498
    g.on_bar("SPY", bar(t0, 600, 600.2, 596.9, 597.0), t0 + timedelta(minutes=5))
    g.submit(spy_sig(side="BUY", entry=597, stop=596, target=599), t0 + timedelta(minutes=10))
    g.on_bar("SPY", bar(t0, 597, 599.2, 596.9, 599.1), t0 + timedelta(minutes=15))   # +$250 -> +$748
    d = g.check(spy_sig(entry=599, stop=600, target=597), t0 + timedelta(minutes=20))
    assert not d.approved and any("daily goal" in r for r in d.reasons)

    g2 = spy_gw()
    for k in range(2):
        tk = t0 + timedelta(minutes=10 * k)
        g2.submit(spy_sig(), tk)
        g2.on_bar("SPY", bar(tk, 600, 601.1, 599.9, 601.0), tk + timedelta(minutes=5))   # -$166 each
    g2.submit(spy_sig(entry=600, stop=601.5, target=597), t0 + timedelta(minutes=30))
    g2.on_bar("SPY", bar(t0, 600, 601.6, 599.9, 601.5), t0 + timedelta(minutes=35))
    d = g2.check(spy_sig(), t0 + timedelta(minutes=40))
    assert not d.approved
    assert any("done for the day" in r or "trades today" in r or "kill switch" in r for r in d.reasons)


def test_three_trades_a_day_max():
    g = spy_gw()
    t0 = et(10, 0)
    for k in range(3):
        tk = t0 + timedelta(minutes=10 * k)
        assert g.submit(spy_sig(entry=600, stop=601, target=599), tk).approved
        g.on_bar("SPY", bar(tk, 600, 600.1, 599.95, 600.0), tk + timedelta(minutes=5))
        g.reduce(g.journal.open_trades()[0]["id"], 166, 600.0, "test flat", tk + timedelta(minutes=6))
    d = g.check(spy_sig(), t0 + timedelta(minutes=40))
    assert not d.approved and any("3 trades today" in r for r in d.reasons)


def test_old_journal_rows_default_to_long(tmp_path):
    import sqlite3
    p = tmp_path / "old.db"
    db = sqlite3.connect(p)
    from tradebot.journal import SCHEMA
    db.executescript(SCHEMA.replace(",\n    side TEXT NOT NULL DEFAULT 'BUY'", ""))
    db.execute("INSERT INTO trades (opened_at, account, asset_class, symbol, setup, who, mode, entry, stop, "
               "initial_stop, qty, remaining_qty, risk_dollars) VALUES ('2026-12-01T15:00:00+00:00','webull',"
               "'stock','AAPL','B','x','paper',10,9,9,1,1,1)")
    db.commit()
    db.close()
    j = Journal(p)
    assert j.open_trades()[0]["side"] == "BUY"


# --- rules + autopilot on synthetic SPY bars ------------------------------------
def _session(day: int, start_px: float, path):
    """5-min bars 9:30-15:55 ET on 2026-12-<day>; `path(i)` gives the close of bar i."""
    out, px = [], start_px
    for i in range(78):
        t = et(9, 30, day) + timedelta(minutes=5 * i)
        c = path(i)
        o = px
        out.append(bar(t, o, max(o, c) + 0.3, min(o, c) - 0.3, c, 1000.0))
        px = c
    return out


def downtrend_with_pullback():
    prev = _session(7, 600.0, lambda i: 600.0 + 0.01 * (i % 3))
    def path(i):
        if i < 3:
            return 600.0 - 0.1 * i
        if i < 20:
            return 599.7 - 0.15 * (i - 3)   # trending down below VWAP
        if i == 20:
            return 597.6                    # pullback up toward the 20 EMA
        if i == 21:
            return 597.2                    # bearish engulfing back down
        return 597.2
    today = _session(8, 600.0, path)
    # make bar 21 a clean bearish engulfing of bar 20, with volume
    b20, b21 = today[20], today[21]
    today[20] = bar(b20.ts, 597.1, 598.4, 597.05, 597.6, 1000.0)    # pullback tags the 20 EMA
    today[21] = bar(b21.ts, 597.7, 597.75, 596.95, 597.0, 1500.0)   # bearish engulfing
    return prev + today


def test_scan_finds_a_short_vwap_pullback_with_candle_and_checklist():
    bars = downtrend_with_pullback()
    upto = bars[: 78 + 22]
    ctx = build_context(upto, daily_closes=[610.0] * 19 + [590.0])
    ideas = scan(ctx, DayParams())
    shorts = [i for i in ideas if i.side == SHORT and i.setup.startswith("B")]
    assert shorts, [i.reason() for i in ideas]
    idea = shorts[0]
    assert idea.candle == "bearish engulfing"
    rules = {c.rule: c.ok for c in idea.checks}
    assert rules["confirming candle"] and rules["SPY below VWAP (intraday trend down)"]
    assert idea.stop > idea.entry and idea.target(2) < idea.entry
    assert not [i for i in ideas if i.side == LONG and i.passed]


def test_daily_trend_filter_blocks_shorts_in_an_uptrend():
    bars = downtrend_with_pullback()[: 78 + 22]
    ctx = build_context(bars, daily_closes=[590.0] * 19 + [610.0])
    shorts = [i for i in scan(ctx, DayParams()) if i.side == SHORT and i.setup.startswith("B")]
    assert shorts and not shorts[0].passed
    assert not {c.rule: c.ok for c in shorts[0].checks}["daily trend agrees (SPY below its 20-day average)"]


def test_autopilot_logs_ideas_and_opens_a_short(monkeypatch):
    for k in ("SPYDAY_SETUPS", "SPYDAY_SIDES", "SPYDAY_TARGET_R", "SPYDAY_TIME_STOP_MIN", "SPYDAY_DAILY_TREND"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("SPYDAY_TIME_STOP_MIN", "60")
    g = spy_gw()
    closes = DailyCloses(fetch=lambda: [(date(2026, 11, d), 610.0) for d in range(1, 20)] + [(date(2026, 12, 7), 590.0)])
    trader = SpyDayTrader(g, closes=closes, log=lambda *_: None)
    bars = downtrend_with_pullback()
    upto = bars[: 78 + 22]
    out = trader.step(upto[-1].ts + timedelta(minutes=5), bars=upto)
    assert any("SHORT" in line for line in out), out
    (t,) = g.journal.open_trades("spyday")
    assert t["side"] == "SELL" and t["time_stop_at"]
    kinds = [e["kind"] for e in g.journal.events("spyday")]
    assert "idea" in kinds and "entry" in kinds
    assert trader.step(upto[-1].ts + timedelta(minutes=5), bars=upto) == []   # same bar: nothing new


# --- dashboard view + pause --------------------------------------------------
def test_dashboard_pause_blocks_autopilot_entries_but_not_exits():
    g = spy_gw()
    t0 = et(10, 0)
    g.submit(spy_sig(), t0)
    g.journal.log_event("daemon", "pause", None, {"reason": "phone"}, ts=t0)
    d = g.check(spy_sig(side="BUY", entry=600, stop=599, target=602), t0 + timedelta(minutes=5))
    assert not d.approved and "paused from the dashboard" in d.reasons[0]
    acts = g.on_bar("SPY", bar(t0, 600, 601.2, 599.9, 601.0), t0 + timedelta(minutes=5))
    assert any("stop" in a for a in acts)        # stops still watched while paused
    g.journal.log_event("daemon", "resume", None, {"reason": "back"}, ts=t0 + timedelta(minutes=6))
    assert g.check(spy_sig(), t0 + timedelta(minutes=7)).approved


def test_view_lists_todays_ideas_once_with_the_risk_gate_answer(monkeypatch):
    from tradebot.spyday_view import SpyChart, journal_part
    monkeypatch.delenv("SPYDAY_TIME_STOP_MIN", raising=False)
    g = spy_gw()
    closes = DailyCloses(fetch=lambda: [(date(2026, 11, d), 610.0) for d in range(1, 20)] + [(date(2026, 12, 7), 590.0)])
    trader = SpyDayTrader(g, closes=closes, log=lambda *_: None)
    bars = downtrend_with_pullback()
    now = bars[99].ts + timedelta(minutes=5)
    trader.step(now, bars=bars[:100])
    trader._last_bar = None
    trader.step(now, bars=bars[:100])            # same bar logged twice: shown once
    part = journal_part(g.journal, now, g.risk.cfg)
    taken = [i for i in part["ideas"] if i["passed"]]
    assert len(taken) == 1 and taken[0]["side"] == "SELL"
    assert taken[0]["risk_gate"]["approved"] is True
    assert part["trades_today"] == 1 and part["limits"]["max_trades"] == 3
    assert {c["rule"] for c in taken[0]["checks"]} >= {"confirming candle", "pullback tagged VWAP / 20 EMA"}

    chart = SpyChart(bars_fn=lambda: bars[:100], closes=closes, clock=lambda: now.timestamp()).get()
    assert len(chart["bars"]) == 22 and len(chart["vwap"]) == 22 and len(chart["ema20"]) == 22
    assert chart["prev_high"] and chart["or_low"] and chart["daily_trend"] == "down"


def test_server_serves_the_spy_chart_route():
    import json as _json
    import queue
    import urllib.request
    from tradebot.webhook import WebhookServer
    srv = WebhookServer("127.0.0.1", 0, "x" * 20, queue.Queue(), lambda: {"ok": True},
                        spy_fn=lambda: {"bars": [[1, 2, 3, 1, 2, 10]]})
    srv.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{srv.port}/api/spyday", timeout=5) as r:
            assert _json.loads(r.read())["bars"][0][5] == 10
    finally:
        srv.stop()
