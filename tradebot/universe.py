"""Dynamic symbol lists (Freqtrade calls these pairlists).

In an autopilot spec (TRADEBOT_AUTOPILOTS or `tradebot run`), besides plain symbols you can write:
  crypto:  topN     -> the N Coinbase USD pairs with the most 24h dollar volume (stablecoins skipped)
  stocks:  activeN  -> Alpaca's N most active stocks by volume, priced $5 or more
Plain symbols are always kept; lists are refreshed every hour.

    TRADEBOT_AUTOPILOTS=crypto top15 | stocks SPY QQQ AAPL NVDA TSLA active15
"""
from __future__ import annotations

import json
import re
import time
import urllib.request

PRODUCTS_URL = "https://api.coinbase.com/api/v3/brokerage/market/products?product_type=SPOT"
STABLECOINS = {"USDT", "USDC", "DAI", "PYUSD", "EURC", "USDS", "GUSD", "TUSD", "FDUSD", "USDE", "RLUSD", "PAX", "BUSD"}
_TOP = re.compile(r"^top(\d+)$", re.I)
_ACTIVE = re.compile(r"^active(\d+)$", re.I)
REFRESH_SECONDS = 3600


def _get_json(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": "tradebot/0.1"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read())


def top_crypto(n: int, fetch=_get_json) -> list[str]:
    products = fetch(PRODUCTS_URL).get("products", [])
    usd = [
        p for p in products
        if p.get("quote_currency_id") == "USD" and p.get("status") == "online"
        and not p.get("trading_disabled") and not p.get("is_disabled") and not p.get("view_only")
        and p.get("base_currency_id", "").upper() not in STABLECOINS
    ]
    usd.sort(key=lambda p: float(p.get("approximate_quote_24h_volume") or 0), reverse=True)
    return [p["product_id"] for p in usd[:n]]


def active_stocks(n: int, client=None, min_price: float = 5.0) -> list[str]:
    from .alpaca import DATA_HOST, AlpacaClient
    if client is None:
        if not AlpacaClient.configured():
            return []
        client = AlpacaClient()
    actives = client._request(DATA_HOST, "/v1beta1/screener/stocks/most-actives", {"by": "volume", "top": 100})
    syms = [m["symbol"] for m in actives.get("most_actives", []) if m.get("symbol", "").isalpha()]
    if not syms:
        return []
    snaps = client._request(DATA_HOST, "/v2/stocks/snapshots", {"symbols": ",".join(syms), "feed": client.feed})
    out = []
    for s in syms:
        price = ((snaps.get(s) or {}).get("latestTrade") or {}).get("p") or 0
        if float(price) >= min_price:
            out.append(s)
        if len(out) >= n:
            break
    return out


class Universe:
    """Resolves an autopilot's words into symbols, refreshing dynamic parts hourly."""

    def __init__(self, words: list[str], market: str, log=print, top=top_crypto, active=active_stocks):
        self.market = market
        self.fixed = [w.upper() for w in words if not (_TOP.match(w) or _ACTIVE.match(w))]
        self.top_n = next((int(m.group(1)) for w in words if (m := _TOP.match(w))), 0)
        self.active_n = next((int(m.group(1)) for w in words if (m := _ACTIVE.match(w))), 0)
        self._log, self._top, self._active = log, top, active
        self._dynamic: list[str] = []
        self._at: float | None = None   # never fetched

    @property
    def dynamic(self) -> bool:
        return bool(self.top_n or self.active_n)

    def symbols(self, now: float | None = None) -> list[str]:
        now = now or time.time()
        if self.dynamic and (self._at is None or now - self._at >= REFRESH_SECONDS):
            try:
                if self.market == "crypto" and self.top_n:
                    fresh = self._top(self.top_n)
                elif self.market == "stocks" and self.active_n:
                    fresh = self._active(self.active_n)
                else:
                    fresh = []
                if fresh:
                    self._dynamic = fresh
                    self._log(f"universe refreshed: {', '.join(fresh)}")
                self._at = now
            except Exception as e:   # keep the last good list
                self._log(f"universe refresh failed ({e}); keeping {len(self._dynamic)} dynamic symbols")
                self._at = now - REFRESH_SECONDS + 300   # retry in 5 min
        seen, out = set(), []
        for s in self.fixed + self._dynamic:
            if s not in seen:
                seen.add(s)
                out.append(s)
        return out
