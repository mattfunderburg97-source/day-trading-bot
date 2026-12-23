"""SQLite trade journal. One row per trade (rulebook columns) plus an audit log of every decision."""
from __future__ import annotations

import csv
import json
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    opened_at TEXT NOT NULL,
    closed_at TEXT,
    account TEXT NOT NULL,
    asset_class TEXT NOT NULL,
    symbol TEXT NOT NULL,
    setup TEXT NOT NULL,
    who TEXT NOT NULL,
    mode TEXT NOT NULL,
    entry REAL NOT NULL,
    stop REAL NOT NULL,
    initial_stop REAL NOT NULL,
    target1 REAL,
    target2 REAL,
    qty REAL NOT NULL,
    remaining_qty REAL NOT NULL,
    risk_dollars REAL NOT NULL,
    exit_price REAL,
    realized REAL NOT NULL DEFAULT 0,
    fees REAL NOT NULL DEFAULT 0,
    pnl REAL,
    r_multiple REAL,
    status TEXT NOT NULL DEFAULT 'open',
    took_partial INTEGER NOT NULL DEFAULT 0,
    followed_rules INTEGER,
    mistake_tag TEXT,
    time_stop_at TEXT,
    exit_by_et TEXT,
    order_ids TEXT,
    note TEXT,
    side TEXT NOT NULL DEFAULT 'BUY'
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,
    account TEXT NOT NULL,
    kind TEXT NOT NULL,
    symbol TEXT,
    detail TEXT
);
CREATE TABLE IF NOT EXISTS marks (
    account TEXT NOT NULL,
    symbol TEXT NOT NULL,
    price REAL NOT NULL,
    ts TEXT NOT NULL,
    PRIMARY KEY (account, symbol)
);
"""

MISTAKE_TAGS = {
    "none", "early entry", "no stop", "moved stop", "chased", "oversized",
    "off-plan symbol", "revenge trade", "held past time stop",
}


def _iso(ts: datetime | None) -> str | None:
    if ts is None:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts.astimezone(timezone.utc).isoformat()


def parse_ts(s: str | None) -> datetime | None:
    return datetime.fromisoformat(s) if s else None


@dataclass
class SetupStats:
    setup: str
    trades: int
    win_rate: float
    avg_win_r: float
    avg_loss_r: float
    expectancy_r: float
    total_pnl: float


class Journal:
    def __init__(self, path: str | Path = "journal.db"):
        self.path = str(path)
        self.db = sqlite3.connect(self.path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(trades)")}
        if "side" not in cols:   # journals made before shorts existed: every trade was a long
            self.db.execute("ALTER TABLE trades ADD COLUMN side TEXT NOT NULL DEFAULT 'BUY'")
            self.db.commit()

    # --- audit log -------------------------------------------------------
    def log_event(self, account: str, kind: str, symbol: str | None, detail: dict, ts: datetime | None = None):
        self.db.execute(
            "INSERT INTO events (ts, account, kind, symbol, detail) VALUES (?,?,?,?,?)",
            (_iso(ts or datetime.now(timezone.utc)), account, kind, symbol, json.dumps(detail, default=str)),
        )
        self.db.commit()

    def events(self, account: str | None = None, limit: int = 50) -> list[sqlite3.Row]:
        q = "SELECT * FROM events"
        args: tuple = ()
        if account:
            q += " WHERE account=?"
            args = (account,)
        return list(self.db.execute(q + " ORDER BY id DESC LIMIT ?", args + (limit,)))

    # --- last prices (written by the autopilots, read by the dashboard) ---
    def set_mark(self, account: str, symbol: str, price: float, ts: datetime | None = None):
        self.db.execute("INSERT OR REPLACE INTO marks (account, symbol, price, ts) VALUES (?,?,?,?)",
                        (account, symbol, float(price), _iso(ts or datetime.now(timezone.utc))))
        self.db.commit()

    def marks(self) -> dict[tuple[str, str], tuple[float, str]]:
        return {(r["account"], r["symbol"]): (r["price"], r["ts"]) for r in self.db.execute("SELECT * FROM marks")}

    # --- trades ----------------------------------------------------------
    def open_trade(self, **f) -> int:
        f.setdefault("initial_stop", f["stop"])
        f.setdefault("remaining_qty", f["qty"])
        for k in ("opened_at", "time_stop_at"):
            if isinstance(f.get(k), datetime):
                f[k] = _iso(f[k])
        cols = ",".join(f)
        cur = self.db.execute(f"INSERT INTO trades ({cols}) VALUES ({','.join('?' * len(f))})", tuple(f.values()))
        self.db.commit()
        return int(cur.lastrowid)

    def update_trade(self, trade_id: int, **f):
        for k in ("closed_at",):
            if isinstance(f.get(k), datetime):
                f[k] = _iso(f[k])
        sets = ",".join(f"{k}=?" for k in f)
        self.db.execute(f"UPDATE trades SET {sets} WHERE id=?", (*f.values(), trade_id))
        self.db.commit()

    def get(self, trade_id: int) -> sqlite3.Row:
        return self.db.execute("SELECT * FROM trades WHERE id=?", (trade_id,)).fetchone()

    def open_trades(self, account: str | None = None) -> list[sqlite3.Row]:
        q, args = "SELECT * FROM trades WHERE status='open'", ()
        if account:
            q, args = q + " AND account=?", (account,)
        return list(self.db.execute(q + " ORDER BY id", args))

    def closed_trades(self, account: str | None = None) -> list[sqlite3.Row]:
        q, args = "SELECT * FROM trades WHERE status='closed'", ()
        if account:
            q, args = q + " AND account=?", (account,)
        return list(self.db.execute(q + " ORDER BY closed_at", args))

    def add_manual_trade(
        self, *, account: str, asset_class: str, symbol: str, setup: str, entry: float, stop: float,
        exit_price: float, qty: float, opened_at: datetime, closed_at: datetime | None = None,
        target: float | None = None, fees: float = 0.0, who: str = "Matthew",
        followed_rules: bool = True, mistake_tag: str = "none", note: str = "", side: str = "BUY",
        mode: str = "manual",
    ) -> int:
        """Journal a trade Matthew placed by hand, so organic trades get the same stats."""
        side = side.upper()
        if side not in ("BUY", "SELL"):
            raise ValueError("side must be BUY (long) or SELL (short)")
        d = 1 if side == "BUY" else -1
        if (entry - stop) * d <= 0:
            raise ValueError("long trades need the stop below entry" if d == 1 else "short trades need the stop above entry")
        if qty <= 0:
            raise ValueError("quantity must be positive")
        if mistake_tag not in MISTAKE_TAGS:
            raise ValueError(f"mistake_tag must be one of {sorted(MISTAKE_TAGS)}")
        risk = abs(entry - stop) * qty
        pnl = d * (exit_price - entry) * qty - fees
        tid = self.open_trade(
            opened_at=opened_at, account=account, asset_class=asset_class, symbol=symbol.upper(),
            setup=setup, who=who, mode=mode, entry=entry, stop=stop, target1=target,
            target2=target, qty=qty, risk_dollars=risk, note=note, side=side,
        )
        self.update_trade(
            tid, closed_at=closed_at or opened_at, exit_price=exit_price, realized=pnl + fees, fees=fees,
            pnl=pnl, r_multiple=pnl / risk if risk else 0.0, status="closed", remaining_qty=0,
            followed_rules=int(followed_rules), mistake_tag=mistake_tag,
        )
        return tid

    # --- stats -----------------------------------------------------------
    def stats(self, account: str | None = None) -> list[SetupStats]:
        by: dict[str, list[sqlite3.Row]] = {}
        for t in self.closed_trades(account):
            by.setdefault(t["setup"], []).append(t)
        rows = [_stats(k, v) for k, v in sorted(by.items())]
        allt = [t for v in by.values() for t in v]
        if allt:
            rows.append(_stats("ALL", allt))
        return rows

    def export_csv(self, path: str | Path) -> int:
        cols = ["opened_at", "account", "symbol", "setup", "who", "entry", "initial_stop", "target1",
                "qty", "risk_dollars", "exit_price", "pnl", "r_multiple", "followed_rules", "mistake_tag",
                "mode", "note"]
        rows = self.closed_trades()
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(cols)
            for r in rows:
                w.writerow([r[c] for c in cols])
        return len(rows)


def _stats(name: str, trades: list[sqlite3.Row]) -> SetupStats:
    rs = [t["r_multiple"] or 0.0 for t in trades]
    wins = [r for r in rs if r > 0]
    losses = [r for r in rs if r <= 0]
    wr = len(wins) / len(rs)
    aw = sum(wins) / len(wins) if wins else 0.0
    al = abs(sum(losses) / len(losses)) if losses else 0.0
    return SetupStats(
        setup=name, trades=len(rs), win_rate=wr, avg_win_r=aw, avg_loss_r=al,
        expectancy_r=wr * aw - (1 - wr) * al, total_pnl=sum(t["pnl"] or 0.0 for t in trades),
    )
