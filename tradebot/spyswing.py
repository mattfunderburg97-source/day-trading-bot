"""The SPY RSI(2) swing autopilot: `tradebot run spyswing --auto`.

Once a trading day, between 15:50 and 15:58 ET (the risk gate allows entries only then):
1. an open trade: sell if SPY is above its 5-day average or has been held 10 days;
2. no open trade: buy if SPY is above its 200-day average and the 2-day RSI is under 10;
3. the check, taken or not, is logged as an "idea" event and sent to Discord when it trades.
All day, every new 5-minute bar: the gateway watches the safety stop. This is a swing setup
(config.SWING_SETUPS): no target, no 15:55 flatten, it holds overnight.

Settings (.env): SPYSWING_RISK_DOLLARS=250 (loss at the safety stop), SPYSWING_MAX_POSITION=100000.
"""
from __future__ import annotations

from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone

from .indicators import ET, et_date
from .journal import parse_ts
from .market_hours import is_trading_day, shift_for_early_close
from .models import AssetClass, Bar, Signal
from .setups.spy_swing import SETUP, SwingParams, entry_idea, exit_reason
from .spyday import spy_bars

SYMBOL = "SPY"
DECIDE_FROM = "15:50"   # bar that closes at 15:55


class DailyBars:
    """SPY daily (date, high, low, close) for the last ~14 months, refreshed once per ET day."""

    def __init__(self, fetch=None):
        self._fetch = fetch
        self._day: date | None = None
        self._rows: list[tuple[date, float, float, float]] = []

    def _default_fetch(self):
        from .alpaca import AlpacaClient
        if AlpacaClient.configured():
            try:
                return [(date.fromisoformat(d), h, l, c) for d, h, l, c in AlpacaClient().stock_daily_bars(SYMBOL, 420)]
            except Exception:
                pass
        import yfinance as yf
        df = yf.Ticker(SYMBOL).history(period="2y", interval="1d")
        return sorted((ts.date(), float(r["High"]), float(r["Low"]), float(r["Close"])) for ts, r in df.iterrows())

    def before(self, day: date):
        if self._day != day or not self._rows:
            try:
                self._rows = (self._fetch or self._default_fetch)()
                self._day = day
            except Exception:
                pass
        rows = [r for r in self._rows if r[0] < day]
        return [r[3] for r in rows], [r[1] for r in rows], [r[2] for r in rows], [r[0] for r in rows]


class SpySwingTrader:
    def __init__(self, gw, bars_fn=spy_bars, daily: DailyBars | None = None, params: SwingParams = SwingParams(),
                 log=print, news=None):
        self.gw = gw
        self.bars_fn = bars_fn
        self.daily = daily or DailyBars()
        self.p = params
        self.log = log
        self._last_bar = None
        self._decided: date | None = None
        if news is None:
            from .news import News
            news = News()
        self.news = news   # context only: shown with each decision, never blocks a trade

    def describe(self) -> str:
        p = self.p
        return (f"SPY RSI(2) swing: buy near the close when SPY is above its {p.trend_days}-day average and the "
                f"2-day RSI is under {p.rsi_max:g}; sell when it closes above its {p.exit_sma_days}-day average, "
                f"at a {p.stop_atr:g}x{p.atr_days}-day-range safety stop, or after {p.max_hold_days} days")

    def _open(self):
        return [t for t in self.gw.journal.open_trades(self.gw.account) if t["symbol"] == SYMBOL]

    def step(self, now: datetime | None = None, bars: list[Bar] | None = None) -> list[str]:
        now = now or datetime.now(timezone.utc)
        bars = bars if bars is not None else self.bars_fn()
        out: list[str] = []
        if not bars or bars[-1].ts == self._last_bar:
            return out
        self._last_bar = bars[-1].ts
        last = bars[-1]
        close_at = last.ts + timedelta(minutes=5)
        if self._open():
            self.gw.journal.set_mark(self.gw.account, SYMBOL, last.close, close_at)
        out += self.gw.on_bar(SYMBOL, last, close_at)   # safety stop and kill switch

        today = et_date(last.ts)
        hm = last.ts.astimezone(ET).strftime("%H:%M")
        decide_at = shift_for_early_close(DECIDE_FROM, today)
        if hm < decide_at or self._decided == today or not is_trading_day(today):
            return out
        if (now - close_at) > timedelta(minutes=8):   # stale data: never decide on an old price
            return out
        self._decided = today
        closes, highs, lows, dates = self.daily.before(today)
        price = last.close
        news = self.news.summary(SYMBOL, now)

        for t in self._open():
            held = sum(1 for d in dates if d >= parse_ts(t["opened_at"]).astimezone(ET).date()) 
            why = exit_reason(closes, price, held, self.p)
            self.gw._log("idea", SYMBOL, now, setup=SETUP, side="SELL-TO-CLOSE", entry=price, stop=t["stop"],
                         passed=bool(why), news=news, checks=[{"rule": "exit rule", "ok": bool(why),
                                                    "detail": why or f"held {held} day(s), still below the 5-day average"}])
            if why:
                out.append(self.gw.reduce(t["id"], t["remaining_qty"], price, f"RSI(2) exit: {why}", now))
                self.gw._notify(news)
            else:
                out.append(f"#{t['id']} SPY: holding (day {held}), no exit signal today")
            return out

        idea = entry_idea(closes, highs, lows, price, self.p)
        if idea is None:
            out.append(f"not enough daily history ({len(closes)} days) to check the RSI(2) rule")
            return out
        self.gw._log("idea", SYMBOL, now, setup=SETUP, side="BUY", entry=idea.entry, stop=idea.stop,
                     passed=idea.passed, news=news, checks=[asdict(c) for c in idea.checks])
        if not idea.passed:
            out.append(f"{now.astimezone(ET):%H:%M} RSI(2): no trade today ({idea.reason()})")
            return out
        sig = Signal(symbol=SYMBOL, asset_class=AssetClass.STOCK, setup=SETUP, entry=idea.entry, stop=idea.stop,
                     ts=last.ts, reason=idea.reason()[:900],
                     time_stop_hours=None)
        d = self.gw.submit(sig, now)
        if d.approved:
            self.gw._notify(news)
        out.append(f"{SETUP} BUY {idea.entry:.2f} safety stop {idea.stop:.2f}: {d}")
        return out
