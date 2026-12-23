"""Video strategies on SPY 5-min 2019-2026, written as exact rules. One trade a day (the first signal),
entries 9:45-15:30 ET, flat at 15:55, target 2R, cost $0.02/share round trip. Train <2024, holdout 2024+.
Luck check: flip each trade's direction at random 2,000 times (same days, times, stops); how often does
luck do as well as the real rule?
Run: python -m tradebot.research.video_strategies data/SPY_5m.json.gz"""
import sys, random, statistics as st
from collections import defaultdict
from datetime import date
from .daytrade import load, session_only
from ..setups.spy_day import et_date, to_et_hm
bars = session_only(load(sys.argv[1]))
D = defaultdict(list)
for b in bars: D[et_date(b.ts)].append(b)
days = [d for d in sorted(D) if len(D[d]) >= 70]
CUT = date(2024, 1, 1)
def play(day_bars, k, side, entry, stop, tr=2.0):
    """Walk from bar k+1; returns R for the given side (and for the flipped side, same distance)."""
    risk = abs(entry - stop); tgt = entry + side * tr * risk
    cost = 0.02 / risk
    for b in day_bars[k+1:]:
        if to_et_hm(b.ts) >= "15:55": return side * (b.open - entry) / risk - cost
        if side > 0 and b.low <= stop: return -1 - cost
        if side < 0 and b.high >= stop: return -1 - cost
        if side > 0 and b.high >= tgt: return tr - cost
        if side < 0 and b.low <= tgt: return tr - cost
    return side * (day_bars[-1].close - entry) / risk - cost
def ok_window(b): return "09:45" <= to_et_hm(b.ts) <= "15:30"

def fvg(d, prev):
    B = D[d]
    for i in range(2, len(B)):
        a, c = B[i-2], B[i]
        if not ok_window(c): continue
        for side, gap in ((1, c.low - a.high), (-1, a.low - c.high)):
            if gap <= c.close * 0.0005: continue
            mid = (c.low + a.high) / 2 if side > 0 else (a.low + c.high) / 2
            stop = a.low if side > 0 else a.high
            if abs(mid - stop) < mid * 0.0008: continue
            for k in range(i+1, min(i+13, len(B))):           # limit order waits 1 hour
                if not ok_window(B[k]): break
                if (side > 0 and B[k].low <= mid) or (side < 0 and B[k].high >= mid):
                    if (side > 0 and B[k].low <= stop) or (side < 0 and B[k].high >= stop): return (B, k, side, mid, stop, "stopped in fill bar")
                    return (B, k, side, mid, stop, "")
            return None   # first gap of the day didn't fill: no trade (one setup a day)
    return None

def sweep(d, prev):
    B = D[d]; P = D[prev]; pdh = max(b.high for b in P); pdl = min(b.low for b in P)
    swept = None
    for i, b in enumerate(B):
        if not ok_window(b) and to_et_hm(b.ts) > "15:30": break
        if swept is None:
            if b.low < pdl and b.close > pdl: swept = (1, b.low, b.high)
            elif b.high > pdh and b.close < pdh: swept = (-1, b.high, b.low)
            continue
        side, ext, trig = swept
        if ok_window(b) and ((side > 0 and b.close > trig) or (side < 0 and b.close < trig)):
            if abs(b.close - ext) < b.close * 0.0008: return None
            return (B, i, side, b.close, ext, "")
    return None

def crt(d, prev):
    B = D[d]; H = [B[i:i+12] for i in range(0, len(B) - 11, 12)]   # hourly candles from 9:30
    for h in range(1, len(H)):
        A, C = H[h-1], H[h]
        ah, al = max(b.high for b in A), min(b.low for b in A)
        ch, cl_, cc = max(b.high for b in C), min(b.low for b in C), C[-1].close
        k = B.index(C[-1])
        if not ok_window(C[-1]): continue
        if cl_ < al and al < cc < ah: side, stop, tgt = 1, cl_, ah
        elif ch > ah and al < cc < ah: side, stop, tgt = -1, ch, al
        else: continue
        r = abs(tgt - cc) / abs(cc - stop) if abs(cc - stop) > 0 else 0
        if abs(cc - stop) < cc * 0.0008 or r < 1: continue
        return (B, k, side, cc, stop, f"{r:.2f}")
    return None

rng = random.Random(19)
for name, fn in (("Fair value gap fill (limit at the middle, stop past the gap, 2R)", fvg),
                 ("Liquidity sweep of yesterday's high/low, then break (2R)", sweep),
                 ("Candle range theory, hourly candles (target = other side of the range)", crt)):
    trades = []
    for i in range(1, len(days)):
        s = fn(days[i], days[i-1])
        if not s: continue
        B, k, side, e, stop, note = s
        tr = float(note) if fn is crt else 2.0
        if note == "stopped in fill bar":
            r_real, r_flip = -1 - 0.02 / abs(e - stop), None
        else:
            r_real = play(B, k, side, e, stop, tr)
            r_flip = play(B, k, -side, e, e + side * abs(e - stop), tr)
        trades.append((days[i], r_real, r_flip))
    def s(t):
        v = [x[1] for x in t]
        return f"{len(v):4d} trades win {sum(x>0 for x in v)/len(v):4.0%} avg {st.mean(v):+.3f}R total {sum(v):+6.1f}R  (~${st.mean(v)*250:+.0f}/trade at $250 risk)"
    real = sum(x[1] for x in trades)
    beat = 0
    for _ in range(2000):
        tot = sum((x[2] if (x[2] is not None and rng.random() < 0.5) else x[1]) for x in trades)
        beat += tot >= real
    yrs = defaultdict(float)
    for x in trades: yrs[x[0].year] += x[1]
    print(f"\n{name}\n  train   {s([x for x in trades if x[0] < CUT])}\n  holdout {s([x for x in trades if x[0] >= CUT])}"
          f"\n  years   " + " ".join(f"{y}:{v:+.0f}R" for y, v in sorted(yrs.items())) +
          f"\n  luck check: random coin-flip directions did as well {beat/2000:.0%} of the time")
