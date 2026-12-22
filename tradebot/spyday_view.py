"""Data for the dashboard's "Why this trade" tab (the SPY day trader).

- chart(): today's SPY 5-minute candles with the lines the rules use (VWAP, 9 and 20 EMA,
  opening range, prior-day high/low). Network only, no journal, cached per 5-minute bar, so the
  web server thread may call it (GET /api/spyday).
- journal_part(): the ideas the autopilot logged today (taken and skipped, each with its rule
  checklist) and today's SPY trades. Reads sqlite, so it runs on the daemon's main thread as part
  of the regular dashboard snapshot.
"""
from __future__ import annotations

import json
import threading
import time
from datetime import datetime, timezone

from .indicators import ET, ema, et_date, to_et_hm, vwap

ACCOUNT = "spyday"


def _r(x, nd=2):
    return None if x is None or x != x else round(float(x), nd)


class SpyChart:
    def __init__(self, bars_fn=None, closes=None, clock=time.time):
        self._bars_fn = bars_fn
        self._closes = closes
        self.clock = clock
        self._cache: tuple[float, dict] | None = None
        self._lock = threading.Lock()

    def _deps(self):
        if self._bars_fn is None or self._closes is None:
            from .spyday import DailyCloses, spy_bars
            self._bars_fn = self._bars_fn or spy_bars
            self._closes = self._closes or DailyCloses()
        return self._bars_fn, self._closes

    def get(self) -> dict:
        with self._lock:
            now = self.clock()
            boundary = now - now % 300
            if self._cache and self._cache[0] >= boundary:
                return self._cache[1]
            try:
                data = self._build()
            except Exception as e:   # keep the last good chart; say what went wrong
                data = dict(self._cache[1]) if self._cache else {"bars": []}
                data["error"] = f"{type(e).__name__}: {e}"[:160]
                self._cache = (boundary - 240, data)   # retry within a minute
                return data
            self._cache = (boundary, data)
            return data

    def _build(self) -> dict:
        bars_fn, closes = self._deps()
        bars = bars_fn()
        if not bars:
            return {"bars": [], "error": "no SPY bars yet"}
        day = et_date(bars[-1].ts)
        today = [b for b in bars if et_date(b.ts) == day]
        prev = [b for b in bars if et_date(b.ts) < day]
        prev_day = et_date(prev[-1].ts) if prev else None
        pd = [b for b in prev if et_date(b.ts) == prev_day]
        cl = [b.close for b in bars]
        e9, e20 = ema(cl, 9), ema(cl, 20)
        off = len(bars) - len(today)
        vw = vwap(today)
        opening = [b for b in today if to_et_hm(b.ts) < "09:45"]
        dc = closes.before(day)
        sma20 = sum(dc[-20:]) / 20 if len(dc) >= 20 else None
        return {
            "day": day.isoformat(),
            "bars": [[int(b.ts.timestamp()), _r(b.open), _r(b.high), _r(b.low), _r(b.close), int(b.volume)]
                     for b in today],
            "vwap": [_r(x) for x in vw],
            "ema9": [_r(x) for x in e9[off:]],
            "ema20": [_r(x) for x in e20[off:]],
            "or_high": _r(max(b.high for b in opening)) if len(opening) >= 3 else None,
            "or_low": _r(min(b.low for b in opening)) if len(opening) >= 3 else None,
            "prev_high": _r(max(b.high for b in pd)) if pd else None,
            "prev_low": _r(min(b.low for b in pd)) if pd else None,
            "prev_close": _r(dc[-1]) if dc else None,
            "sma20": _r(sma20),
            "daily_trend": None if sma20 is None else ("up" if dc[-1] > sma20 else "down"),
            "generated": datetime.fromtimestamp(self.clock(), timezone.utc).isoformat(),
        }


def journal_part(j, now: datetime, risk_cfg=None, limit: int = 60) -> dict:
    """Today's ideas (newest first, one per bar+setup+side) and SPY day trades, plus the day's limits."""
    today = now.astimezone(ET).date()
    ideas, seen = [], set()
    for e in j.db.execute("SELECT ts, detail FROM events WHERE account=? AND kind='idea' ORDER BY id DESC LIMIT 400",
                          (ACCOUNT,)):
        ts = datetime.fromisoformat(e["ts"])
        if ts.astimezone(ET).date() != today:
            break
        d = json.loads(e["detail"] or "{}")
        key = (d.get("bar"), d.get("setup"), d.get("side"))
        if key in seen:
            continue
        seen.add(key)
        ideas.append({"ts": e["ts"], **d})
        if len(ideas) >= limit:
            break
    decisions = {}
    for e in j.db.execute("SELECT ts, kind, detail FROM events WHERE account=? AND kind IN ('pass','block') "
                          "ORDER BY id DESC LIMIT 200", (ACCOUNT,)):
        d = json.loads(e["detail"] or "{}")
        k = (d.get("setup"), d.get("entry"), d.get("stop"))
        if k not in decisions or e["kind"] == "pass":   # a taken trade stays "taken" even if re-checked later
            decisions[k] = (e["kind"], d.get("reasons") or [])
    for i in ideas:
        k = decisions.get((i.get("setup"), i.get("entry"), i.get("stop")))
        if i.get("passed") and k:
            i["risk_gate"] = {"approved": k[0] == "pass", "reasons": k[1]}
    trades = []
    pnl = 0.0
    n = 0
    for t in j.db.execute("SELECT * FROM trades WHERE account=? ORDER BY id DESC LIMIT 50", (ACCOUNT,)):
        if datetime.fromisoformat(t["opened_at"]).astimezone(ET).date() != today:
            continue
        n += 1
        pnl += t["pnl"] or 0.0
        trades.append({k: t[k] for k in ("id", "setup", "side", "opened_at", "closed_at", "entry", "stop",
                                          "initial_stop", "target2", "exit_price", "qty", "pnl", "r_multiple",
                                          "status", "note")})
    limits = None
    if risk_cfg is not None and getattr(risk_cfg, "profile", "") == "spyday":
        limits = {"risk": risk_cfg.risk_dollars, "max_trades": risk_cfg.max_trades_per_day,
                  "goal": risk_cfg.daily_goal_dollars, "loss": risk_cfg.daily_loss_dollars}
    return {"ideas": ideas, "trades": trades, "trades_today": n, "pnl_today": round(pnl, 2), "limits": limits}
