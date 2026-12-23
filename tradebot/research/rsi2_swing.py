"""RSI(2) SPY swing, executed like the bot: decide and fill at the 15:55 price (close of the 15:50 bar).
Safety stop checked on every 5-min bar. Train <2024, holdout 2024+.
Run: python -m tradebot.research.rsi2_swing data/SPY_5m.json.gz"""
import sys, statistics as st
from collections import defaultdict
from datetime import date
from .daytrade import load, session_only
from ..setups.spy_day import et_date, to_et_hm
bars = session_only(load(sys.argv[1]))
D = defaultdict(list)
for b in bars: D[et_date(b.ts)].append(b)
days = [d for d in sorted(D) if any(to_et_hm(b.ts) == "15:50" for b in D[d])]
px = {d: next(b.close for b in D[d] if to_et_hm(b.ts) == "15:50") for d in days}
cl = {d: D[d][-1].close for d in days}             # official-ish close, used for history
hi = {d: max(b.high for b in D[d]) for d in days}; lo = {d: min(b.low for b in D[d]) for d in days}
CUT = date(2024, 1, 1)
def atr10(i):
    trs = [max(hi[days[k]], cl[days[k-1]]) - min(lo[days[k]], cl[days[k-1]]) for k in range(i-10, i)]
    return sum(trs) / 10
def run(stop_kind, max_hold=10, risk=250.0, cap=200_000.0):
    out = []; i = 201
    while i < len(days) - 1:
        d = days[i]; hist = [cl[x] for x in days[i-200:i]]; p = px[d]
        c3 = [cl[days[i-2]], cl[days[i-1]], p]
        g = sum(max(c3[k] - c3[k-1], 0) for k in (1, 2)); l = sum(max(c3[k-1] - c3[k], 0) for k in (1, 2))
        r2 = 100 if l == 0 else 100 - 100 / (1 + g / l)
        if not (p > sum(hist) / 200 and r2 < 10): i += 1; continue
        a = atr10(i)
        stop = {"none": 0.0, "2.5atr": p - 2.5 * a, "3atr": p - 3 * a, "4atr": p - 4 * a, "5pct": p * 0.95}[stop_kind]
        per = p - stop if stop else p * 0.05            # with no stop, size as if 5% risk
        qty = int(min(risk / per, cap / p)); exit_px = None; j = i + 1; why = ""
        while j < len(days):
            dj = days[j]
            for b in D[dj]:
                if to_et_hm(b.ts) > "15:50": break
                if stop and b.low <= stop: exit_px = min(stop, b.open); why = "stop"; break
            if exit_px: break
            sma5 = (sum(cl[days[k]] for k in range(j-4, j)) + px[dj]) / 5
            if px[dj] > sma5: exit_px = px[dj]; why = "sma5"; break
            if j - i >= max_hold: exit_px = px[dj]; why = "maxhold"; break
            j += 1
        if exit_px is None: break
        pnl = (exit_px - p) * qty - 0.02 * qty
        out.append((d, pnl, (exit_px - p) / per, why, qty * p)); i = j + 1
    return out
def s(t):
    if not t: return "0"
    v = [x[1] for x in t]; r = [x[2] for x in t]
    return f"{len(t):3d} trades win {sum(x>0 for x in v)/len(v):4.0%} avg {st.mean(r):+.2f}R ${st.mean(v):+7.0f}/trade total ${sum(v):+8.0f}"
for k in ("none", "5pct", "4atr", "3atr", "2.5atr"):
    for mh in (10, 5):
        t = run(k, mh)
        why = defaultdict(int)
        for x in t: why[x[3]] += 1
        print(f"stop {k:6s} maxhold {mh:2d} | train {s([x for x in t if x[0] < CUT])} | holdout {s([x for x in t if x[0] >= CUT])} | exits {dict(why)} | avg position ${st.mean(x[4] for x in t):,.0f}")
