"""Crypto candles from Coinbase Advanced's public market-data endpoint (no API key)."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from ..models import Bar

BASE = "https://api.coinbase.com/api/v3/brokerage/market/products/{product}/candles"
GRANULARITY = {
    1: "ONE_MINUTE", 5: "FIVE_MINUTE", 15: "FIFTEEN_MINUTE", 30: "THIRTY_MINUTE",
    60: "ONE_HOUR", 120: "TWO_HOUR", 240: "FOUR_HOUR", 360: "SIX_HOUR", 1440: "ONE_DAY",
}


class CoinbasePublicData:
    def __init__(self, fetch=None, timeout: float = 10.0):
        self._fetch = fetch or self._http_get
        self.timeout = timeout

    def _http_get(self, url: str) -> dict:
        req = urllib.request.Request(url, headers={"User-Agent": "tradebot/0.1"})
        for attempt in range(3):   # back off on rate limits (many symbols per loop)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                if e.code != 429 or attempt == 2:
                    raise
                time.sleep(1.5 * (attempt + 1))
        raise RuntimeError("unreachable")

    def bars(self, product: str, minutes: int, count: int = 300, end: datetime | None = None) -> list[Bar]:
        """Most recent `count` CLOSED bars (max 350 per call), oldest first."""
        if minutes not in GRANULARITY:
            raise ValueError(f"unsupported granularity {minutes}m")
        count = min(count, 349)
        end_ts = int((end or datetime.now(timezone.utc)).timestamp())
        end_ts -= end_ts % (minutes * 60)  # drop the still-forming bar
        start_ts = end_ts - count * minutes * 60
        q = urllib.parse.urlencode({"start": start_ts, "end": end_ts - 1, "granularity": GRANULARITY[minutes]})
        data = self._fetch(BASE.format(product=product) + "?" + q)
        out = [
            Bar(datetime.fromtimestamp(int(c["start"]), timezone.utc), float(c["open"]), float(c["high"]),
                float(c["low"]), float(c["close"]), float(c["volume"]))
            for c in data.get("candles", [])
        ]
        out.sort(key=lambda b: b.ts)
        return [b for b in out if int(b.ts.timestamp()) + minutes * 60 <= end_ts]

    def last_price(self, product: str) -> float:
        bs = self.bars(product, 1, count=2)
        return bs[-1].close if bs else float("nan")


def polite_sleep(seconds: float) -> None:
    time.sleep(seconds)
