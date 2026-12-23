"""Data for the web dashboard (GET /api/state) and the page itself (GET /).

Everything is rebuilt from the journal, so the dashboard shows exactly what the bot
recorded. snapshot() reads sqlite, so it must run on the daemon's main thread; the
web server only hands out the last snapshot.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from .gateway import OrderGateway
from .trend import TrendRunner, target_weight

PAGE = Path(__file__).resolve().parent / "static" / "dashboard.html"


def _f(x, nd=2):
    return None if x is None else round(float(x), nd)


def equity_curves(runners: list[TrendRunner]) -> list[dict]:
    """Daily trend-account value, from the sleeve equity logged at each decision.

    Each sleeve's last known value carries forward (weekends for SPY), so the total is
    always the sum of every sleeve on that day.
    """
    by_day: dict[str, dict[str, float]] = {}
    keys = []
    for r in runners:
        for sym, s in r.sleeves.items():
            key = f"{r.gw.account}:{sym}"
            keys.append((key, s.allocation * r.gw.base_equity))
            for e in r.gw.journal.db.execute(
                "SELECT ts, detail FROM events WHERE account=? AND symbol=? AND kind='trend_decision' ORDER BY id",
                (r.gw.account, sym),
            ):
                d = json.loads(e["detail"] or "{}")
                day = (d.get("session") or e["ts"][:10])[:10]
                by_day.setdefault(day, {})[key] = d.get("sleeve_equity", 0.0)
    last = dict(keys)
    out = []
    for day in sorted(by_day):
        last.update(by_day[day])
        out.append({"date": day, "value": round(sum(last.values()), 2)})
    return out


def snapshot(day_gateways: dict, runners: list[TrendRunner], closes: dict[str, list[float]],
             prices: dict[str, float], now: datetime | None = None, mode: str = "live",
             benchmark: list[dict] | None = None, heartbeat: dict | None = None) -> dict:
    now = now or datetime.now(timezone.utc)
    accounts = []
    gws: list[OrderGateway] = list(day_gateways.values()) + [r.gw for r in runners]
    for gw in gws:
        s = gw.state(now)
        blocks = gw.risk.account_blocks(s, now)
        accounts.append({
            "account": gw.account, "kind": "trend" if any(r.gw is gw for r in runners) else "day",
            "asset": gw.asset_class.value, "broker": f"{gw.broker.name} ({gw.broker.mode})",
            "start": _f(gw.base_equity), "realized_equity": _f(s.equity), "day_pnl": _f(s.day_pnl),
            "open": list(s.open_symbols), "blocks": blocks, "killed": s.killed_reason,
        })
    sleeves = []
    for r in runners:
        for sym, sl in r.sleeves.items():
            c = closes.get(sym, [])
            px = prices.get(sym) or (c[-1] if c else None)
            t = r.open_trade(sym)
            last = None
            for e in r.gw.journal.events(r.gw.account, limit=500):
                if e["kind"] == "trend_decision" and e["symbol"] == sym:
                    last = {"ts": e["ts"], **json.loads(e["detail"] or "{}")}
                    break
            sleeves.append({
                "account": r.gw.account, "symbol": sym, "rule": sl.label, "allocation": sl.allocation,
                "target": _f(target_weight(sl, c), 3) if c else None, "price": _f(px, 4),
                "sma100": _f(sum(c[-100:]) / 100, 4) if len(c) >= 100 else None,
                "qty": _f(t["remaining_qty"], 6) if t else 0.0, "entry": _f(t["entry"], 4) if t else None,
                "stop": _f(t["stop"], 4) if t else None,
                "unrealized": _f((px - t["entry"]) * t["remaining_qty"]) if t and px else None,
                "sleeve_equity": _f(r.sleeve_equity(sl, px)) if px else None,
                "waiting_after_stop": r.waiting_after_stop(sym),
                "last_decision": last,
                "spark": [_f(x, 4) for x in c[-220:]],
            })
    j = gws[0].journal if gws else None
    trades = []
    if j:
        for t in list(j.db.execute("SELECT * FROM trades ORDER BY id DESC LIMIT 200")):
            trades.append({k: t[k] for k in ("id", "account", "symbol", "setup", "who", "opened_at", "closed_at",
                                              "entry", "exit_price", "qty", "stop", "pnl", "r_multiple",
                                              "status", "fees")})
    events = []
    if j:
        for e in j.db.execute("SELECT * FROM events WHERE kind != 'idea' ORDER BY id DESC LIMIT 300"):
            events.append({"ts": e["ts"], "account": e["account"], "kind": e["kind"], "symbol": e["symbol"],
                           "detail": json.loads(e["detail"] or "{}")})
    positions = open_positions(j, {r.gw.account for r in runners}) if j else []
    spy = None
    if j:
        from .spyday_view import journal_part
        sgw = day_gateways.get("spyday")
        spy = journal_part(j, now, sgw.risk.cfg if sgw else None)
    goal = goal_progress(j, now, positions, sleeves) if j else None
    return {
        "mode": mode, "generated": now.isoformat(), "heartbeat": heartbeat or {},
        "positions": positions, "goal": goal, "spyday": spy,
        "accounts": accounts, "sleeves": sleeves, "trades": trades, "events": events,
        "equity": equity_curves(runners), "benchmark": benchmark or [],
        "trend_start": _f(sum(r.gw.base_equity for r in runners)),
    }


def open_positions(j, trend_accounts: set[str]) -> list[dict]:
    """Open day/paper trades (not the trend sleeves) with the autopilots' latest price."""
    marks = j.marks()
    out = []
    for t in j.open_trades():
        if t["account"] in trend_accounts:
            continue
        m = marks.get((t["account"], t["symbol"]))
        px = m[0] if m else None
        final = t["target2"] or t["target1"]
        d = -1 if (t["side"] if "side" in t.keys() else "BUY") == "SELL" else 1
        out.append({
            "id": t["id"], "account": t["account"], "symbol": t["symbol"], "setup": t["setup"],
            "opened_at": t["opened_at"], "qty": _f(t["remaining_qty"], 6), "entry": _f(t["entry"], 6),
            "stop": _f(t["stop"], 6), "target": _f(final, 6), "price": _f(px, 6), "price_at": m[1] if m else None,
            "side": "SHORT" if d < 0 else "LONG",
            "unrealized": _f(d * (px - t["entry"]) * t["remaining_qty"] + (t["realized"] or 0)) if px else None,
            "to_target": _f((px - t["entry"]) / (final - t["entry"]), 3) if px and final and final != t["entry"] else None,
        })
    return out


def goal_settings() -> dict:
    """GOAL_PROFIT (dollars), GOAL_START (YYYY-MM-DD) and GOAL_DAYS from .env."""
    import os
    return {
        "profit": float(os.environ.get("GOAL_PROFIT") or 0),
        "start": (os.environ.get("GOAL_START") or "").strip(),
        "days": int(os.environ.get("GOAL_DAYS") or 14),
    }


def goal_progress(j, now: datetime, positions: list[dict], sleeves: list[dict]) -> dict | None:
    """Paper P&L since GOAL_START across every account: closed trades plus open positions."""
    g = goal_settings()
    if g["profit"] <= 0 or not g["start"]:
        return None
    from datetime import date, timedelta
    start = date.fromisoformat(g["start"])
    end = start + timedelta(days=g["days"])
    rows = list(j.db.execute("SELECT pnl, r_multiple, account FROM trades WHERE status='closed' AND closed_at >= ? "
                             "AND account != 'real'",
                             (start.isoformat(),)))
    realized = sum(r["pnl"] or 0 for r in rows)
    wins = sum(1 for r in rows if (r["pnl"] or 0) > 0)
    unreal = sum(p["unrealized"] or 0 for p in positions) + sum(x["unrealized"] or 0 for x in sleeves)
    total = realized + unreal
    elapsed = max((now.date() - start).days + 1, 1)
    left = max((end - now.date()).days, 0)
    return {
        "target": g["profit"], "start": start.isoformat(), "end": end.isoformat(), "days": g["days"],
        "realized": _f(realized), "unrealized": _f(unreal), "total": _f(total),
        "closed": len(rows), "wins": wins, "days_left": left,
        "per_day_now": _f(total / elapsed), "per_day_needed": _f((g["profit"] - total) / left) if left else None,
        "accounts": sorted({p["account"] for p in positions} | {r["account"] for r in rows}),
    }


def page_html(embedded: dict | None = None) -> str:
    """The dashboard page. With `embedded`, the data is baked in (static preview)."""
    html = PAGE.read_text(encoding="utf-8")
    if embedded is not None:
        data = json.dumps(embedded, separators=(",", ":")).replace("</", "<\\/")
        html = html.replace("<script id=\"embedded\" type=\"application/json\">null</script>",
                            f"<script id=\"embedded\" type=\"application/json\">{data}</script>")
    return html
