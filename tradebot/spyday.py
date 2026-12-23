"""The SPY day-trader autopilot: `tradebot run spyday --auto`.

Every closed 5-minute SPY bar:
1. the gateway manages the open trade (stop, target, time stop, 15:55 flatten);
2. the A/B/C rules (tradebot/setups/spy_day.py) look for longs and shorts;
3. every idea, taken or skipped, is logged as an "idea" event with its full checklist,
   so the dashboard's "Why this trade" panel can show the bot's reasoning;
4. the first idea that passed every rule goes to the risk gate (spyday profile: $250 risk,
   3 trades/day, one position, done at +$500 / -$500).

Settings (.env), defaults from the backtest:
  SPYDAY_SETUPS=ABC       which rules run
  SPYDAY_SIDES=BS         B = longs, S = shorts
  SPYDAY_TARGET_R=2       one target at this many R
  SPYDAY_TIME_STOP_MIN=   out after this many minutes if neither stop nor target hit (blank = hold to 15:55)
  SPYDAY_DAILY_TREND=1    longs only above the 20-day average, shorts only below
"""
from __future__ import annotations

import os
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone

from .indicators import ET, et_date
from .models import AssetClass, Bar, Signal
from .setups.spy_day import DayIdea, DayParams, build_context, scan

SYMBOL = "SPY"
ACCOUNT_NOTE = "spyday"


def params_from_env() -> tuple[DayParams, str, float, int | None]:
    sides = (os.environ.get("SPYDAY_SIDES") or "BS").upper()
    letters = (os.environ.get("SPYDAY_SETUPS") or "ABC").upper()
    target_r = float(os.environ.get("SPYDAY_TARGET_R") or 2.0)
    ts = (os.environ.get("SPYDAY_TIME_STOP_MIN") or "").strip()
    regime = (os.environ.get("SPYDAY_DAILY_TREND") or "1").strip() != "0"
    return DayParams(sides=sides, use_daily_regime=regime), letters, target_r, int(ts) if ts else None


def to_signal(idea: DayIdea, target_r: float, time_stop_min: int | None) -> Signal:
    return Signal(
        symbol=SYMBOL, asset_class=AssetClass.STOCK, setup=idea.setup, entry=idea.entry, stop=idea.stop,
        target2=idea.target(target_r), ts=idea.ts, reason=idea.reason()[:900], side=idea.side,
        time_stop_hours=(time_stop_min / 60) if time_stop_min else None, single_target=True,
    )


def idea_event(idea: DayIdea, target_r: float) -> dict:
    return {"setup": idea.setup, "side": idea.side, "entry": idea.entry, "stop": idea.stop,
            "target": idea.target(target_r), "bar": idea.ts.isoformat() if idea.ts else None,
            "candle": idea.candle, "passed": idea.passed, "checks": [asdict(c) for c in idea.checks]}


class DailyCloses:
    """SPY daily closes, refreshed once per ET day (Alpaca first, Yahoo as fallback)."""

    def __init__(self, fetch=None, symbol: str = SYMBOL):
        self._fetch = fetch
        self.symbol = symbol
        self._day: date | None = None
        self._rows: list[tuple[date, float]] = []

    def _default_fetch(self) -> list[tuple[date, float]]:
        from .alpaca import AlpacaClient
        if AlpacaClient.configured():
            try:
                return [(date.fromisoformat(d), c) for d, c in AlpacaClient().stock_daily_closes(self.symbol, 60)]
            except Exception:
                pass
        import yfinance as yf
        df = yf.Ticker(self.symbol).history(period="3mo", interval="1d")
        return sorted((ts.date(), float(r["Close"])) for ts, r in df.iterrows())

    def before(self, day: date) -> list[float]:
        if self._day != day or not self._rows:
            try:
                self._rows = (self._fetch or self._default_fetch)()
                self._day = day
            except Exception:
                pass
        return [c for d, c in self._rows if d < day]


def five_min_bars(symbol: str, days: int = 5) -> list[Bar]:
    """Closed regular-session 5-minute bars. Real-time first: Alpaca IEX (prices real-time, volume
    partial), then Yahoo."""
    from .data.stocks import _alpaca_bars, stock_bars
    try:
        bars = _alpaca_bars(symbol, 5, days)
    except Exception:
        bars = []
    return bars or stock_bars(symbol, 5, days)


def spy_bars(days: int = 5) -> list[Bar]:
    return five_min_bars(SYMBOL, days)


class SpyDayTrader:
    def __init__(self, gw, bars_fn=spy_bars, closes: DailyCloses | None = None, log=print):
        self.gw = gw
        self.bars_fn = bars_fn
        self.closes = closes or DailyCloses()
        self.log = log
        self.params, self.letters, self.target_r, self.time_stop_min = params_from_env()
        self._last_bar = None

    def describe(self) -> str:
        p = self.params
        return (f"SPY day trader: rules {self.letters}, sides {p.sides}, target {self.target_r:g}R, "
                f"time stop {self.time_stop_min or 'none (15:55 flatten)'}"
                f"{' min' if self.time_stop_min else ''}, daily-trend filter {'on' if p.use_daily_regime else 'off'}")

    def step(self, now: datetime | None = None, bars: list[Bar] | None = None) -> list[str]:
        now = now or datetime.now(timezone.utc)
        bars = bars if bars is not None else self.bars_fn()
        out: list[str] = []
        if not bars or bars[-1].ts == self._last_bar:
            return out
        self._last_bar = bars[-1].ts
        last = bars[-1]
        close_at = last.ts + timedelta(minutes=5)
        if any(t["symbol"] == SYMBOL for t in self.gw.journal.open_trades(self.gw.account)):
            self.gw.journal.set_mark(self.gw.account, SYMBOL, last.close, close_at)
        out += self.gw.on_bar(SYMBOL, last, close_at)
        ctx = build_context(bars, self.closes.before(et_date(last.ts)))
        if ctx is None:
            return out
        ideas = scan(ctx, self.params, self.letters)
        for idea in ideas:
            self.gw._log("idea", SYMBOL, now, **idea_event(idea, self.target_r))
        passed = [i for i in ideas if i.passed]
        if passed:
            sig = to_signal(passed[0], self.target_r, self.time_stop_min)
            d = self.gw.submit(sig, now)
            side = "SHORT" if sig.side == "SELL" else "LONG"
            out.append(f"{sig.setup} {side} {sig.entry} stop {sig.stop} target {sig.target2}: {d}")
        elif ideas:
            out.append(f"{now.astimezone(ET):%H:%M} {len(ideas)} idea(s), none passed every rule")
        return out
