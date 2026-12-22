"""SPY day trader: the rulebook's A/B/C ideas, both directions, with candlestick confirmation.

Every check is recorded in a checklist (rule, passed, detail), so the dashboard can show
*why* a trade was taken or skipped. Runs on 5-minute regular-session bars.

A  Opening-range breakout (or breakdown): first 5-min close beyond the 9:30-9:45 range,
   on the VWAP side of the move, with a strong candle and above-average volume.
B  VWAP pullback: 30 min trending on one side of VWAP and the 20 EMA (9 EMA leading), a
   pullback that tags VWAP/20 EMA, then a confirming candle back in the trend's direction.
C  Level reversal: price tags a key level (prior-day high/low, opening-range high/low) and
   prints a reversal candle (engulfing, hammer / shooting star) that closes back across it.

Shared filters: entries 9:45-15:30 ET only; market regime (SPY's own 5-min trend vs VWAP,
optional daily trend) must agree with the trade's direction.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from typing import Sequence

from .. import candles
from ..indicators import atr, ema, vwap
from ..indicators import et_date as _et_date
from ..indicators import to_et_hm as _to_et_hm
from ..models import Bar

# Time-zone conversion is most of the cost when a backtest rebuilds the context every bar.
et_date = lru_cache(maxsize=250_000)(_et_date)
to_et_hm = lru_cache(maxsize=250_000)(_to_et_hm)

LONG, SHORT = "BUY", "SELL"


@dataclass
class Check:
    rule: str
    ok: bool
    detail: str = ""


@dataclass
class DayIdea:
    setup: str
    side: str
    entry: float
    stop: float
    ts: object
    checks: list[Check]
    candle: str | None = None

    @property
    def passed(self) -> bool:
        return all(c.ok for c in self.checks)

    @property
    def risk(self) -> float:
        return abs(self.entry - self.stop)

    def target(self, r_mult: float) -> float:
        d = 1 if self.side == LONG else -1
        return round(self.entry + d * r_mult * self.risk, 2)

    def reason(self) -> str:
        return "; ".join(f"{'✓' if c.ok else '✗'} {c.rule}" + (f" ({c.detail})" if c.detail else "")
                         for c in self.checks)


@dataclass(frozen=True)
class DayParams:
    entry_start: str = "09:45"
    entry_end: str = "15:30"
    orb_end: str = "11:00"
    or_min_pct: float = 0.0010     # opening range must be at least 0.10% wide ...
    or_max_pct: float = 0.0100     # ... and at most 1.0%
    vol_mult: float = 1.2          # trigger bar volume vs the session's average bar
    level_tol_atr: float = 0.25    # "tagged the level" = within 0.25 ATR
    stop_buffer_atr: float = 0.10  # stops sit this far beyond the swing/candle
    min_risk_pct: float = 0.0008   # stop at least 0.08% away (SPY noise floor)
    max_risk_atr: float = 2.5      # skip if the stop is more than 2.5 ATR away
    use_daily_regime: bool = True  # longs only above the 20-day average, shorts only below
    use_candles: bool = True       # require the candlestick confirmation (off = test without)
    sides: str = "BS"              # B = longs, S = shorts


@dataclass
class DayContext:
    """Everything the setups need about the current bar, computed once."""
    bars: list[Bar]                 # recent history, last = the bar that just closed
    today: list[Bar]
    vw: float
    e9: float
    e20: float
    atr: float
    or_high: float | None
    or_low: float | None
    prev_high: float | None
    prev_low: float | None
    daily_trend: int                # +1 above 20-day SMA, -1 below, 0 unknown
    hm: str
    vw_series: list[float] = field(default_factory=list)
    e20_series: list[float | None] = field(default_factory=list)
    e9_series: list[float | None] = field(default_factory=list)


def build_context(bars: Sequence[Bar], daily_closes: Sequence[float] | None = None) -> DayContext | None:
    """bars: 5-min regular-session bars (a few days of history is plenty)."""
    if len(bars) < 30:
        return None
    hist = list(bars[-200:])
    last = hist[-1]
    day = et_date(last.ts)
    today = [b for b in hist if et_date(b.ts) == day]
    if not today:
        return None
    vw_today = vwap(today, et_date)
    pad = len(hist) - len(today)
    vw_series = [float("nan")] * pad + vw_today
    closes = [b.close for b in hist]
    e9s, e20s = ema(closes, 9), ema(closes, 20)
    a = atr(hist, 14)[-1]
    opening = [b for b in today if to_et_hm(b.ts) < "09:45"]
    or_done = len(opening) >= 3
    prev = [b for b in hist if et_date(b.ts) < day]
    prev_day = et_date(prev[-1].ts) if prev else None
    pd_bars = [b for b in prev if et_date(b.ts) == prev_day]
    trend = 0
    if daily_closes and len(daily_closes) >= 20:
        sma20 = sum(daily_closes[-20:]) / 20
        trend = 1 if daily_closes[-1] > sma20 else -1
    return DayContext(
        bars=hist, today=today, vw=vw_today[-1], e9=e9s[-1], e20=e20s[-1], atr=a or 0.0,
        or_high=max(b.high for b in opening) if or_done else None,
        or_low=min(b.low for b in opening) if or_done else None,
        prev_high=max(b.high for b in pd_bars) if pd_bars else None,
        prev_low=min(b.low for b in pd_bars) if pd_bars else None,
        daily_trend=trend, hm=to_et_hm(last.ts), vw_series=vw_series, e20_series=e20s, e9_series=e9s,
    )


def _common(ctx: DayContext, side: str, p: DayParams) -> list[Check]:
    last = ctx.bars[-1]
    checks = [Check("entry window 9:45-15:30 ET", p.entry_start <= ctx.hm < p.entry_end, ctx.hm)]
    if side == LONG:
        checks.append(Check("SPY above VWAP (intraday trend up)", last.close > ctx.vw,
                            f"{last.close:.2f} vs VWAP {ctx.vw:.2f}"))
    else:
        checks.append(Check("SPY below VWAP (intraday trend down)", last.close < ctx.vw,
                            f"{last.close:.2f} vs VWAP {ctx.vw:.2f}"))
    if p.use_daily_regime:
        want = 1 if side == LONG else -1
        label = "above" if side == LONG else "below"
        checks.append(Check(f"daily trend agrees (SPY {label} its 20-day average)",
                            ctx.daily_trend == want, {1: "above", -1: "below", 0: "unknown"}[ctx.daily_trend]))
    return checks


def _risk_checks(entry: float, stop: float, ctx: DayContext, p: DayParams) -> list[Check]:
    r = abs(entry - stop)
    return [
        Check("stop far enough to survive noise", r >= entry * p.min_risk_pct, f"{r:.2f} = {r / entry:.2%}"),
        Check("stop not too wide", ctx.atr > 0 and r <= p.max_risk_atr * ctx.atr,
              f"{r / ctx.atr:.1f} ATR" if ctx.atr else "no ATR"),
    ]


def _avg_vol(ctx: DayContext) -> float:
    prior = ctx.today[:-1] or ctx.today
    return sum(b.volume for b in prior) / len(prior)


def orb(ctx: DayContext, side: str, p: DayParams) -> DayIdea | None:
    """A: first 5-min close beyond the opening range. Returns None if the range is not set."""
    if ctx.or_high is None:
        return None
    last = ctx.bars[-1]
    hi, lo = ctx.or_high, ctx.or_low
    after = [b for b in ctx.today if to_et_hm(b.ts) >= "09:45"]
    if side == LONG:
        broke = last.close > hi
        first = not any(b.close > hi for b in after[:-1])
        cname = candles.bullish_signal(ctx.bars) if p.use_candles else "n/a"
        stop = (hi + lo) / 2 - p.stop_buffer_atr * ctx.atr
    else:
        broke = last.close < lo
        first = not any(b.close < lo for b in after[:-1])
        cname = candles.bearish_signal(ctx.bars) if p.use_candles else "n/a"
        stop = (hi + lo) / 2 + p.stop_buffer_atr * ctx.atr
    if not broke or not first or ctx.hm >= p.orb_end:
        return None   # only the first close beyond the range, inside the ORB window, is this setup
    width = (hi - lo) / hi
    entry = last.close
    checks = _common(ctx, side, p) + [
        Check("before 11:00 ET (ORB window)", ctx.hm < p.orb_end, ctx.hm),
        Check("first close beyond the opening range", first, f"OR {lo:.2f}-{hi:.2f}"),
        Check("opening range 0.10%-1.0% wide", p.or_min_pct <= width <= p.or_max_pct, f"{width:.2%}"),
        Check("breakout volume above average", last.volume >= p.vol_mult * _avg_vol(ctx),
              f"{last.volume / max(_avg_vol(ctx), 1):.1f}x"),
        Check("confirming candle", cname is not None, cname or "none"),
    ] + _risk_checks(entry, stop, ctx, p)
    return DayIdea("A: ORB", side, round(entry, 2), round(stop, 2), last.ts, checks, cname)


def vwap_pull(ctx: DayContext, side: str, p: DayParams, trend_bars: int = 6) -> DayIdea | None:
    """B: trend on one side of VWAP/20 EMA, pullback that tags them, confirming candle."""
    bars, n = ctx.bars, len(ctx.bars)
    if len(ctx.today) < trend_bars + 3:
        return None
    last = bars[-1]
    vw, e20, e9 = ctx.vw_series, ctx.e20_series, ctx.e9_series
    win = range(n - 2 - trend_bars, n - 2)
    tol = 0.1 * ctx.atr
    if side == LONG:
        trend = all(e20[i] is not None and bars[i].close > vw[i] and bars[i].close > e20[i] for i in win)
        lead = e9[-1] is not None and e9[-1] > e20[-1]
        tagged = any(bars[i].low <= max(vw[i], e20[i]) + tol for i in (n - 2, n - 1))
        back = last.close > vw[-1] and last.close > e20[-1]
        cname = candles.bullish_signal(bars) if p.use_candles else "n/a"
        stop = min(b.low for b in bars[-3:]) - p.stop_buffer_atr * ctx.atr
    else:
        trend = all(e20[i] is not None and bars[i].close < vw[i] and bars[i].close < e20[i] for i in win)
        lead = e9[-1] is not None and e9[-1] < e20[-1]
        tagged = any(bars[i].high >= min(vw[i], e20[i]) - tol for i in (n - 2, n - 1))
        back = last.close < vw[-1] and last.close < e20[-1]
        cname = candles.bearish_signal(bars) if p.use_candles else "n/a"
        stop = max(b.high for b in bars[-3:]) + p.stop_buffer_atr * ctx.atr
    if not (trend and tagged):
        return None   # not this setup at all; don't flood the skip list
    entry = last.close
    word = "above" if side == LONG else "below"
    checks = _common(ctx, side, p) + [
        Check(f"30 min {word} VWAP and 20 EMA", trend),
        Check("9 EMA leading the 20 EMA", lead, f"9 EMA {e9[-1]:.2f} / 20 EMA {e20[-1]:.2f}"),
        Check("pullback tagged VWAP / 20 EMA", tagged),
        Check(f"closed back {word} VWAP and 20 EMA", back),
        Check("confirming candle", cname is not None, cname or "none"),
        Check("volume not drying up", last.volume >= 0.5 * _avg_vol(ctx),
              f"{last.volume / max(_avg_vol(ctx), 1):.1f}x"),
    ] + _risk_checks(entry, stop, ctx, p)
    return DayIdea("B: VWAP pullback", side, round(entry, 2), round(stop, 2), last.ts, checks, cname)


def level_reversal(ctx: DayContext, side: str, p: DayParams) -> DayIdea | None:
    """C: tag a key level, then a reversal candle that closes back across it."""
    last = ctx.bars[-1]
    tol = p.level_tol_atr * ctx.atr
    if side == LONG:
        levels = [("prior-day low", ctx.prev_low), ("opening-range low", ctx.or_low if ctx.hm >= "10:30" else None)]
        hit = [(nm, lv) for nm, lv in levels if lv and min(b.low for b in ctx.bars[-2:]) <= lv + tol and last.close > lv]
        cname = candles.bullish_signal(ctx.bars, reversal_only=True) if p.use_candles else "n/a"
    else:
        levels = [("prior-day high", ctx.prev_high), ("opening-range high", ctx.or_high if ctx.hm >= "10:30" else None)]
        hit = [(nm, lv) for nm, lv in levels if lv and max(b.high for b in ctx.bars[-2:]) >= lv - tol and last.close < lv]
        cname = candles.bearish_signal(ctx.bars, reversal_only=True) if p.use_candles else "n/a"
    if not hit:
        return None
    name, lv = hit[0]
    entry = last.close
    if side == LONG:
        stop = min(min(b.low for b in ctx.bars[-2:]), lv) - p.stop_buffer_atr * ctx.atr
    else:
        stop = max(max(b.high for b in ctx.bars[-2:]), lv) + p.stop_buffer_atr * ctx.atr
    checks = [Check("entry window 9:45-15:30 ET", p.entry_start <= ctx.hm < p.entry_end, ctx.hm)]
    if p.use_daily_regime:
        want = 1 if side == LONG else -1
        checks.append(Check("daily trend agrees", ctx.daily_trend == want,
                            {1: "above", -1: "below", 0: "unknown"}[ctx.daily_trend] + " 20-day avg"))
    checks += [
        Check(f"tagged the {name}", True, f"{lv:.2f}"),
        Check("reversal candle", cname is not None, cname or "none"),
    ] + _risk_checks(entry, stop, ctx, p)
    return DayIdea("C: Level reversal", side, round(entry, 2), round(stop, 2), last.ts, checks, cname)


SETUPS = {"A": orb, "B": vwap_pull, "C": level_reversal}


def scan(ctx: DayContext, p: DayParams = DayParams(), letters: str = "ABC") -> list[DayIdea]:
    """All ideas this bar produced (passed or not). Callers act only on `idea.passed`."""
    out = []
    for letter in letters:
        fn = SETUPS.get(letter)
        if not fn:
            continue
        for side, code in ((LONG, "B"), (SHORT, "S")):
            if code not in p.sides:
                continue
            idea = fn(ctx, side, p)
            if idea is not None:
                out.append(idea)
    return out


def daily_closes_before(daily: Sequence[tuple[date, float]], day: date) -> list[float]:
    return [c for d, c in daily if d < day]
