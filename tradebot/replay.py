"""Replay saved daily history through the real trend runners, gateway and journal.

    tradebot replay --since 2023-05-16 --journal replay.db --html dashboard-replay.html

Nothing is simulated outside the bot's own code: each day, the stops are checked with
that day's bar and the sleeves make their decision exactly as the daemon would. The
result is a normal journal (inspect it with `tradebot journal ...`) and, optionally, a
static dashboard page with the data baked in. Used for previews and stress tests.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from .brokers import PaperBroker
from .config import RiskConfig
from .dashboard import page_html, snapshot
from .gateway import OrderGateway
from .indicators import ET
from .journal import Journal
from .market_hours import is_trading_day
from .models import AssetClass, Bar
from .research.backtest import load_bars
from .risk import RiskManager, TrendRiskManager
from .trend import DEFAULT_SLEEVES, HISTORY_DIR, TrendRunner

UTC = timezone.utc
ACCOUNT_EQUITY = {"trend-crypto": (AssetClass.CRYPTO, 4000.0), "trend-stock": (AssetClass.STOCK, 6000.0)}


def build(journal: Journal, sleeves=None, equity=None):
    sleeves = sleeves or DEFAULT_SLEEVES
    equity = equity or ACCOUNT_EQUITY
    runners = []
    for account, sl in sleeves.items():
        asset, eq = equity[account]
        risk = TrendRiskManager()
        gw = OrderGateway(account, asset, PaperBroker(f"{account}-paper", fee_rate=risk.fee_rate(asset)),
                          journal, eq, risk, who="trend runner (replay)")
        runners.append(TrendRunner(gw, sl))
    cfg = RiskConfig()
    day = {AssetClass.STOCK: OrderGateway("webull", AssetClass.STOCK, PaperBroker("webull-paper"), journal,
                                          10000, RiskManager(cfg)),
           AssetClass.CRYPTO: OrderGateway("coinbase", AssetClass.CRYPTO, PaperBroker("coinbase-paper"),
                                           journal, 3000, RiskManager(cfg))}
    return day, runners


def replay(journal: Journal, since: str, until: str | None = None, history_dir: Path = HISTORY_DIR,
           progress=None):
    day, runners = build(journal)
    bars = {sym: load_bars(history_dir / f"{sym}.csv") for r in runners for sym in r.sleeves}
    # one ordered stream of (decision time, runner, symbol, index) across all sleeves
    steps = []
    for r in runners:
        for sym, sl in r.sleeves.items():
            b = bars[sym]
            for i, d in enumerate(b.dates):
                if d < since or (until and d > until):
                    continue
                dd = datetime.fromisoformat(d).date()
                if sl.asset_class is AssetClass.CRYPTO:
                    when = datetime.combine(dd + timedelta(days=1), time(0, 5), UTC)
                else:
                    if not is_trading_day(dd):
                        continue
                    when = datetime.combine(dd, time(15, 52), ET)
                steps.append((when, r, sym, i))
    steps.sort(key=lambda s: s[0])
    for n, (when, r, sym, i) in enumerate(steps):
        b = bars[sym]
        c = b.close[i]
        o = b.open[i]
        bar_ts = datetime.fromisoformat(b.dates[i]).replace(tzinfo=UTC)
        r.gw.on_bar(sym, Bar(bar_ts, o, max(o, c), min(o, c), c, 0.0), when - timedelta(minutes=1))
        r.decide(sym, b.close[:i + 1], c, when, session=b.dates[i])
        if progress and n % 250 == 0:
            progress(n, len(steps))
    closes = {sym: b.close[:max(i for (_, _, s, i) in steps if s == sym) + 1] for sym, b in bars.items()}
    last_when = steps[-1][0] if steps else datetime.now(UTC)
    return day, runners, bars, closes, last_when


def buy_and_hold(runners, bars, since: str) -> list[dict]:
    """Same money, same split, bought on day one and never touched (no costs)."""
    legs = []
    for r in runners:
        for sym, sl in r.sleeves.items():
            b = bars[sym]
            i0 = next(i for i, d in enumerate(b.dates) if d >= since)
            legs.append((dict(zip(b.dates[i0:], b.close[i0:])), b.close[i0], sl.allocation * r.gw.base_equity))
    dates = sorted(set().union(*[l[0].keys() for l in legs]))
    last = [l[1] for l in legs]
    out = []
    for d in dates:
        for k, (px, _, _) in enumerate(legs):
            last[k] = px.get(d, last[k])
        out.append({"date": d, "value": round(sum(a * p / p0 for p, (_, p0, a) in zip(last, legs)), 2)})
    return out


def replay_snapshot(journal_path: str | Path, since: str, until: str | None = None, progress=None) -> dict:
    j = Journal(journal_path)
    day, runners, bars, closes, when = replay(j, since, until, progress=progress)
    prices = {s: c[-1] for s, c in closes.items()}
    snap = snapshot(day, runners, closes, prices, now=when, mode="replay",
                    benchmark=buy_and_hold(runners, bars, since))
    snap["replay"] = {"since": since, "until": max(e["date"] for e in snap["equity"]) if snap["equity"] else None}
    return snap


def write_preview(snap: dict, out: str | Path) -> Path:
    p = Path(out)
    p.write_text(page_html(embedded=snap), encoding="utf-8")
    return p
