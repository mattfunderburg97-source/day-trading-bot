"""The backtests must follow the live bot: same rules, same caps, realistic stop fills, early closes."""
import urllib.error
from datetime import date, datetime, timedelta

from tradebot.config import RiskConfig
from tradebot.indicators import ET
from tradebot.market_hours import is_trading_day
from tradebot.models import Bar
from tradebot.notify import Notifier
from tradebot.research import rsi2_swing as bt
from tradebot.research.daytrade import session_only
from tradebot.setups.spy_day import to_et_hm


def day_bars(d, price, last=None, hours=6.5):
    """Flat 5-minute bars at `price`; the decision bar onward at `last`."""
    t = datetime(d.year, d.month, d.day, 9, 30, tzinfo=ET)
    n = int(hours * 12)
    out = []
    for k in range(n):
        px = last if last is not None and k >= n - 2 else price
        out.append(Bar(t + timedelta(minutes=5 * k), px, px + 0.5, px - 0.5, px, 1000))
    return out


def dip_history(start=date(2025, 1, 2), n=205):
    """A steady climb, then two sharp down days: the last day is an entry. Returns (bars, last day, its price)."""
    bars, d, px, k = [], start, 400.0, 0
    while k < n:
        if is_trading_day(d):
            px += 0.5 if k < n - 2 else -4.0
            bars += day_bars(d, px)
            k += 1
        d += timedelta(days=1)
    return bars, d, px


def next_day(d):
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def test_uses_live_position_cap_and_rounding():
    cfg = RiskConfig.spyswing()
    assert cfg.max_position_dollars == 100_000
    assert bt.size(500.0, 499.9, cfg) == 200             # 2,500 shares by risk, capped at $100k
    assert bt.size(500.0, 470.0, cfg) == 8               # 250 / 30, rounded down


def test_stop_sells_at_the_next_bar_open_like_the_live_bot():
    bars, d, px = dip_history()
    d = next_day(d)
    crash = day_bars(d, px)
    crash[10] = Bar(crash[10].ts, px, px, 300.0, 310.0, 1000)       # touches the stop, closes far below
    crash[11] = Bar(crash[11].ts, 305.0, 306.0, 304.0, 305.0, 1000)
    data = bt.Days(bars + crash)
    live, ideal = bt.run(data), bt.run(data, stop_fill="stop")
    assert [t.why for t in live] == [t.why for t in ideal] == ["stop"]
    assert live[0].exit == 305.0
    assert ideal[0].exit > 305.0 and live[0].pnl < ideal[0].pnl


def test_exit_uses_the_5_day_average():
    bars, d, px = dip_history()
    d = next_day(d)
    t = bt.run(bt.Days(bars + day_bars(d, px, last=px + 20)))
    assert [x.why for x in t] == ["5-day avg"] and t[0].exit == px + 20


def test_early_close_drops_after_hours_and_decides_at_1255():
    xmas_eve = date(2025, 12, 24)
    bars = day_bars(xmas_eve, 500.0)                      # SIP data keeps going until 16:00
    kept = session_only(bars)
    assert to_et_hm(kept[-1].ts) == "12:55"
    data = bt.Days(bars)
    assert to_et_hm(data.bars[0][data.decide[0]].ts) == "12:50"
    assert to_et_hm(session_only(day_bars(date(2025, 12, 23), 500.0))[-1].ts) == "15:55"


def test_failed_alert_is_logged_without_the_url(capsys):
    url = "https://discord.com/api/webhooks/1/SECRET"

    def refuse(text):
        raise urllib.error.HTTPError(url, 404, "nope", {}, None)
    Notifier(url, sender=refuse).send("End-of-day review\nline two", wait=True)
    out = capsys.readouterr().out
    assert "alert NOT delivered (HTTP 404): End-of-day review" in out
    assert "SECRET" not in out and "line two" not in out
