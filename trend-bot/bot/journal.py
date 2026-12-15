"""Trade journal: every order, fill, equity snapshot and event goes into SQLite.

SQLite is a single file (data/journal.db), survives restarts, and can be opened with
any SQLite viewer or exported to CSV (python -m bot export).
"""
from __future__ import annotations

import csv
import sqlite3
import threading
from datetime import datetime
from pathlib import Path

from .models import Fill, Order

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    id INTEGER, run_id TEXT, time TEXT, symbol TEXT, asset_class TEXT, side TEXT, qty REAL,
    order_type TEXT, limit_price REAL, stop_price REAL, status TEXT, reject_reason TEXT,
    strategy TEXT, reason TEXT
);
CREATE TABLE IF NOT EXISTS fills (
    order_id INTEGER, run_id TEXT, time TEXT, symbol TEXT, asset_class TEXT, side TEXT, qty REAL,
    price REAL, commission REAL, realized_pnl REAL, strategy TEXT
);
CREATE TABLE IF NOT EXISTS equity (
    run_id TEXT, time TEXT, equity REAL, cash REAL, open_positions INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    run_id TEXT, time TEXT, level TEXT, message TEXT
);
CREATE INDEX IF NOT EXISTS idx_fills_run ON fills(run_id);
CREATE INDEX IF NOT EXISTS idx_equity_run ON equity(run_id);
"""


class Journal:
    def __init__(self, path: str | Path, run_id: str):
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self._lock = threading.Lock()   # webhook thread + engine thread both write
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute("PRAGMA journal_mode=WAL")
        self._db.executescript(SCHEMA)
        self._db.commit()

    def _exec(self, sql: str, params: tuple) -> None:
        with self._lock:
            self._db.execute(sql, params)
            self._db.commit()

    def query(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            self._db.row_factory = sqlite3.Row
            try:
                return self._db.execute(sql, params).fetchall()
            finally:
                self._db.row_factory = None

    def log_order(self, o: Order, now: datetime) -> None:
        self._exec("INSERT INTO orders VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (o.id, self.run_id, now.isoformat(), o.instrument.symbol, o.instrument.asset_class.value,
                    o.side.value, o.qty, o.order_type.value, o.limit_price, o.stop_price,
                    o.status.value, o.reject_reason, o.strategy, o.reason))

    def log_fill(self, f: Fill) -> None:
        self._exec("INSERT INTO fills VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                   (f.order_id, self.run_id, f.time.isoformat(), f.instrument.symbol,
                    f.instrument.asset_class.value, f.side.value, f.qty, f.price, f.commission,
                    f.realized_pnl, f.strategy))

    def log_equity(self, now: datetime, equity: float, cash: float, open_positions: int) -> None:
        self._exec("INSERT INTO equity VALUES (?,?,?,?,?)",
                   (self.run_id, now.isoformat(), equity, cash, open_positions))

    def log_event(self, now: datetime, message: str, level: str = "INFO") -> None:
        self._exec("INSERT INTO events VALUES (?,?,?,?)", (self.run_id, now.isoformat(), level, message))

    def export_csv(self, out_dir: str | Path) -> list[Path]:
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        written = []
        for table in ("orders", "fills", "equity", "events"):
            rows = self.query(f"SELECT * FROM {table} WHERE run_id=?", (self.run_id,))
            p = out / f"{table}.csv"
            with p.open("w", newline="") as fh:
                w = csv.writer(fh)
                if rows:
                    w.writerow(rows[0].keys())
                w.writerows([tuple(r) for r in rows])
            written.append(p)
        return written

    def close(self) -> None:
        with self._lock:
            self._db.close()
