"""Load bars from CSV: columns ts,open,high,low,close,volume (ts = ISO-8601 or unix seconds)."""
from __future__ import annotations

import csv
from datetime import datetime, timezone
from pathlib import Path

from ..models import Bar


def _ts(v: str) -> datetime:
    v = v.strip()
    if v.replace(".", "", 1).isdigit():
        return datetime.fromtimestamp(float(v), timezone.utc)
    d = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def load_csv(path: str | Path) -> list[Bar]:
    with open(path, newline="") as fh:
        rows = list(csv.DictReader(fh))
    bars = [
        Bar(_ts(r["ts"]), float(r["open"]), float(r["high"]), float(r["low"]), float(r["close"]), float(r["volume"]))
        for r in rows
    ]
    bars.sort(key=lambda b: b.ts)
    return bars
