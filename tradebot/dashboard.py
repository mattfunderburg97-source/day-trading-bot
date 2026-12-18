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
        for e in j.events(limit=300):
            events.append({"ts": e["ts"], "account": e["account"], "kind": e["kind"], "symbol": e["symbol"],
                           "detail": json.loads(e["detail"] or "{}")})
    return {
        "mode": mode, "generated": now.isoformat(), "heartbeat": heartbeat or {},
        "accounts": accounts, "sleeves": sleeves, "trades": trades, "events": events,
        "equity": equity_curves(runners), "benchmark": benchmark or [],
        "trend_start": _f(sum(r.gw.base_equity for r in runners)),
    }


def page_html(embedded: dict | None = None) -> str:
    """The dashboard page. With `embedded`, the data is baked in (static preview)."""
    html = PAGE.read_text(encoding="utf-8")
    if embedded is not None:
        data = json.dumps(embedded, separators=(",", ":")).replace("</", "<\\/")
        html = html.replace("<script id=\"embedded\" type=\"application/json\">null</script>",
                            f"<script id=\"embedded\" type=\"application/json\">{data}</script>")
    return html
