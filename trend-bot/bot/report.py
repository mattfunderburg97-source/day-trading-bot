"""Builds a self-contained HTML dashboard from the journal (no internet / JS libraries needed)."""
from __future__ import annotations

from datetime import datetime
from html import escape

from .journal import Journal

CSS = """
:root{--bg:#0d1117;--panel:#161b22;--line:#30363d;--text:#e6edf3;--muted:#8b949e;
--up:#3fb950;--down:#f85149;--accent:#58a6ff;--warn:#d29922}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--text);
font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif}
.wrap{max-width:1200px;margin:0 auto;padding:24px}
header{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-bottom:20px}
h1{font-size:20px;margin:0}h2{font-size:13px;text-transform:uppercase;letter-spacing:.06em;color:var(--muted);margin:0 0 12px}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:12px;border:1px solid var(--line);margin-left:6px}
.badge.paper{color:var(--accent);border-color:var(--accent)}.badge.ok{color:var(--up);border-color:var(--up)}
.badge.halt{color:var(--down);border-color:var(--down)}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-bottom:16px}
.kpi,.card{background:var(--panel);border:1px solid var(--line);border-radius:10px;padding:14px 16px}
.kpi .l{color:var(--muted);font-size:12px}.kpi .v{font-size:22px;font-weight:600;font-variant-numeric:tabular-nums;margin-top:2px}
.grid{display:grid;grid-template-columns:2fr 1fr;gap:16px;margin-bottom:16px}
@media(max-width:800px){.grid{grid-template-columns:1fr}}
.up{color:var(--up)}.down{color:var(--down)}.muted{color:var(--muted)}
table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}
th,td{text-align:left;padding:6px 8px;border-bottom:1px solid var(--line);white-space:nowrap}
th{color:var(--muted);font-weight:500;font-size:12px}td.n,th.n{text-align:right}
.scroll{max-height:340px;overflow:auto}
.bar{height:8px;border-radius:4px;background:var(--line);position:relative;margin-top:4px}
.bar>span{position:absolute;top:0;bottom:0;border-radius:4px}
.ac{margin-bottom:12px}.ac .row{display:flex;justify-content:space-between}
.lvl-ERROR{color:var(--down)}.lvl-WARN{color:var(--warn)}
footer{color:var(--muted);font-size:12px;margin-top:20px}
"""


def _money(x: float, signed: bool = False) -> str:
    s = f"{x:+,.2f}" if signed else f"{x:,.2f}"
    return ("-$" + s[1:].lstrip("+") if s.startswith("-") else ("+$" + s[1:] if s.startswith("+") else "$" + s))


def _cls(x: float) -> str:
    return "up" if x > 0 else "down" if x < 0 else "muted"


def _equity_svg(points: list[tuple[str, float]], start: float) -> str:
    if len(points) < 2:
        return '<p class="muted">Not enough data yet.</p>'
    w, h, pad = 760, 220, 8
    vals = [v for _, v in points]
    lo, hi = min(vals + [start]), max(vals + [start])
    span = (hi - lo) or 1
    n = len(vals) - 1
    xy = [(pad + i * (w - 2 * pad) / n, pad + (hi - v) * (h - 2 * pad) / span) for i, v in enumerate(vals)]
    path = " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(xy))
    base_y = pad + (hi - start) * (h - 2 * pad) / span
    color = "var(--up)" if vals[-1] >= start else "var(--down)"
    area = path + f" L{xy[-1][0]:.1f},{h - pad} L{xy[0][0]:.1f},{h - pad} Z"
    return f"""<svg viewBox="0 0 {w} {h}" width="100%" role="img" aria-label="Equity curve">
<path d="{area}" fill="{color}" opacity=".08"/>
<line x1="{pad}" x2="{w - pad}" y1="{base_y:.1f}" y2="{base_y:.1f}" stroke="var(--muted)" stroke-dasharray="4 4" stroke-width="1"/>
<path d="{path}" fill="none" stroke="{color}" stroke-width="2"/>
</svg>
<div class="row muted" style="display:flex;justify-content:space-between;font-size:12px">
<span>{escape(points[0][0][:16].replace('T', ' '))}</span><span>dashed = starting equity {_money(start)}</span>
<span>{escape(points[-1][0][:16].replace('T', ' '))}</span></div>"""


def build_dashboard(journal: Journal, starting_cash: float, status: dict | None = None,
                    title: str = "Trading Bot") -> str:
    run = journal.run_id
    eq = [(r["time"], r["equity"]) for r in journal.query(
        "SELECT time, equity FROM equity WHERE run_id=? ORDER BY rowid", (run,))]
    # Downsample for the chart
    if len(eq) > 600:
        step = len(eq) // 600 + 1
        eq = eq[::step] + [eq[-1]]
    fills = journal.query("SELECT * FROM fills WHERE run_id=? ORDER BY rowid DESC", (run,))
    rejects = journal.query("SELECT * FROM orders WHERE run_id=? AND status='rejected' ORDER BY rowid DESC LIMIT 50", (run,))
    n_rejects = journal.query("SELECT COUNT(*) c FROM orders WHERE run_id=? AND status='rejected'", (run,))[0]["c"]
    events = journal.query("SELECT * FROM events WHERE run_id=? ORDER BY rowid DESC LIMIT 40", (run,))
    by_class = journal.query("""SELECT asset_class, COUNT(*) n, SUM(realized_pnl) pnl, SUM(commission) fees,
        SUM(CASE WHEN realized_pnl>0 THEN 1 ELSE 0 END) wins, SUM(CASE WHEN realized_pnl<0 THEN 1 ELSE 0 END) losses
        FROM fills WHERE run_id=? GROUP BY asset_class ORDER BY asset_class""", (run,))

    equity = eq[-1][1] if eq else starting_cash
    ret = equity / starting_cash - 1
    realized = sum(r["pnl"] or 0 for r in by_class)
    fees = sum(r["fees"] or 0 for r in by_class)
    wins = sum(r["wins"] or 0 for r in by_class)
    losses = sum(r["losses"] or 0 for r in by_class)
    win_rate = wins / (wins + losses) if wins + losses else 0
    peak, mdd = 0.0, 0.0
    for _, v in eq:
        peak = max(peak, v)
        mdd = max(mdd, (peak - v) / peak if peak else 0)

    st = status or {}
    halted = st.get("halted", False)
    badges = '<span class="badge paper">PAPER</span>' if not st.get("live") else '<span class="badge halt">LIVE</span>'
    badges += '<span class="badge halt">HALTED</span>' if halted else '<span class="badge ok">RUNNING</span>'

    kpis = [
        ("Equity", _money(equity), ""), ("Return", f"{ret:+.2%}", _cls(ret)),
        ("Realized P&L", _money(realized, True), _cls(realized)), ("Fees paid", _money(fees), "muted"),
        ("Trades (fills)", f"{len(fills):,}", ""), ("Win rate (closing fills)", f"{win_rate:.0%}", ""),
        ("Max drawdown", f"{mdd:.2%}", "down" if mdd else ""), ("Orders blocked", f"{n_rejects:,}", "muted"),
    ]
    kpi_html = "".join(f'<div class="kpi"><div class="l">{l}</div><div class="v {c}">{v}</div></div>' for l, v, c in kpis)

    max_abs = max([abs(r["pnl"] or 0) for r in by_class] + [1])
    ac_html = ""
    for r in by_class:
        p = r["pnl"] or 0
        pct = abs(p) / max_abs * 50
        left = 50 if p >= 0 else 50 - pct
        color = "var(--up)" if p >= 0 else "var(--down)"
        ac_html += (f'<div class="ac"><div class="row"><span>{escape(r["asset_class"].title())} '
                    f'<span class="muted">· {r["n"]} fills</span></span><span class="{_cls(p)}">{_money(p, True)}</span></div>'
                    f'<div class="bar"><span style="left:{left:.1f}%;width:{pct:.1f}%;background:{color}"></span></div></div>')
    ac_html = ac_html or '<p class="muted">No trades yet.</p>'

    pos_rows = "".join(
        f'<tr><td>{escape(s)}</td><td class="n">{q:g}</td></tr>' for s, q in (st.get("positions") or {}).items()
    ) or '<tr><td colspan="2" class="muted">Flat</td></tr>'

    fill_rows = "".join(
        f'<tr><td>{escape(f["time"][:16].replace("T", " "))}</td><td>{escape(f["symbol"])}</td>'
        f'<td>{escape(f["asset_class"])}</td><td class="{"up" if f["side"] == "buy" else "down"}">{f["side"].upper()}</td>'
        f'<td class="n">{f["qty"]:g}</td><td class="n">{f["price"]:,.2f}</td><td class="n">{f["commission"]:,.2f}</td>'
        f'<td class="n {_cls(f["realized_pnl"])}">{_money(f["realized_pnl"], True) if f["realized_pnl"] else "—"}</td>'
        f'<td class="muted">{escape(f["strategy"])}</td></tr>' for f in fills[:100])

    rej_rows = "".join(
        f'<tr><td>{escape(r["time"][:16].replace("T", " "))}</td><td>{escape(r["symbol"])}</td>'
        f'<td>{r["side"].upper()} {r["qty"]:g}</td><td class="muted">{escape(r["reject_reason"])}</td></tr>'
        for r in rejects[:15]) or '<tr><td colspan="4" class="muted">None</td></tr>'

    ev_rows = "".join(
        f'<tr><td>{escape(e["time"][:16].replace("T", " "))}</td><td class="lvl-{e["level"]}">{e["level"]}</td>'
        f'<td>{escape(e["message"].splitlines()[0][:160])}</td></tr>' for e in events)

    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{escape(title)}</title>
<style>{CSS}</style></head><body><div class="wrap">
<header><h1>{escape(title)} {badges}</h1>
<span class="muted">Run {escape(run)} · generated {datetime.now().strftime('%Y-%m-%d %H:%M')}</span></header>
<section class="kpis">{kpi_html}</section>
<section class="grid">
  <div class="card"><h2>Equity</h2>{_equity_svg(eq, starting_cash)}</div>
  <div class="card"><h2>Realized P&amp;L by asset class</h2>{ac_html}
    <h2 style="margin-top:18px">Open positions</h2><table><tr><th>Symbol</th><th class="n">Qty</th></tr>{pos_rows}</table></div>
</section>
<section class="card" style="margin-bottom:16px"><h2>Recent fills</h2><div class="scroll"><table>
<tr><th>Time (UTC)</th><th>Symbol</th><th>Class</th><th>Side</th><th class="n">Qty</th><th class="n">Price</th>
<th class="n">Fee</th><th class="n">Realized</th><th>Strategy</th></tr>{fill_rows}</table></div></section>
<section class="grid">
  <div class="card"><h2>Bot log</h2><div class="scroll"><table>{ev_rows}</table></div></div>
  <div class="card"><h2>Blocked orders</h2><div class="scroll"><table>
  <tr><th>Time</th><th>Symbol</th><th>Order</th><th>Why</th></tr>{rej_rows}</table></div></div>
</section>
<footer>Paper trading with simulated prices. Nothing here is real money or a real market quote.</footer>
</div></body></html>"""
