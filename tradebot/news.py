"""Headlines for a symbol (Yahoo Finance search, free and unofficial), for context only.

Borrowed idea from the "Day Trader Skill" pack's news monitor. It does NOT block trades: no news
filter has been tested on our 7 years of SPY data, so it only shows what was in the news when the
bot decided, and flags market-moving events (Fed, inflation, jobs reports...) so a human can judge.
Never raises: no headlines is an empty list.
"""
from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone

from .indicators import ET

BIG_EVENT_WORDS = ("fed ", "fomc", "powell", "rate cut", "rate hike", "cpi", "inflation", "pce", "jobs report",
                   "payrolls", "unemployment", "tariff", "recession", "shutdown", "default", "crash", "selloff",
                   "sell-off", "plunge", "earnings")


@dataclass(frozen=True)
class Headline:
    at: datetime
    publisher: str
    title: str

    @property
    def big_event(self) -> bool:
        t = f" {self.title.lower()} "
        return any(w in t for w in BIG_EVENT_WORDS)

    def line(self) -> str:
        flag = "⚠ " if self.big_event else ""
        return f"{flag}{self.at.astimezone(ET):%a %H:%M} ET, {self.publisher}: {self.title}"


def _yahoo(symbol: str, count: int) -> list[dict]:
    q = urllib.parse.urlencode({"q": symbol, "newsCount": count, "quotesCount": 0})
    req = urllib.request.Request(f"https://query2.finance.yahoo.com/v1/finance/search?{q}",
                                 headers={"User-Agent": "Mozilla/5.0 (tradebot)"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read()).get("news") or []


class News:
    def __init__(self, fetch=_yahoo, ttl: float = 600.0, clock=time.time):
        self.fetch, self.ttl, self.clock = fetch, ttl, clock
        self._cache: dict[str, tuple[float, list[Headline]]] = {}

    def headlines(self, symbol: str, hours: float = 24, now: datetime | None = None, count: int = 10) -> list[Headline]:
        now = now or datetime.now(timezone.utc)
        hit = self._cache.get(symbol)
        if hit and self.clock() - hit[0] < self.ttl:
            rows = hit[1]
        else:
            try:
                raw = self.fetch(symbol, count)
                rows = [Headline(datetime.fromtimestamp(int(n["providerPublishTime"]), timezone.utc),
                                 str(n.get("publisher") or "?"), str(n.get("title") or "").strip())
                        for n in raw if n.get("providerPublishTime") and n.get("title")]
            except Exception:
                rows = []
            self._cache[symbol] = (self.clock(), rows)
        recent = [h for h in rows if 0 <= (now - h.at).total_seconds() <= hours * 3600]
        return sorted(recent, key=lambda h: h.at, reverse=True)

    def summary(self, symbol: str, now: datetime | None = None, n: int = 3) -> str:
        hs = self.headlines(symbol, now=now)
        if not hs:
            return "news: no headlines found in the last 24h"
        big = sum(h.big_event for h in hs)
        head = f"news (last 24h, {len(hs)} headlines" + (f", {big} about market-moving events" if big else "") + "):"
        return "\n".join([head] + [f"  {h.line()}" for h in hs[:n]])
