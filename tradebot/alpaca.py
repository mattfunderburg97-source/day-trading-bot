"""Alpaca integrations beyond placing orders (orders live in brokers/alpaca_paper.py).

- AlpacaClient: read-only calls to the PAPER trading API (account, positions, clock,
  calendar) and the market-data API (daily stock bars, latest stock trade).
- AlpacaMarketData: the daemon's MarketData with stocks from Alpaca (real-time IEX feed)
  and crypto daily candles from Coinbase (UTC days, matching the research data).
- reconcile(): what the journal thinks the bot holds vs what Alpaca says it holds.
- AlpacaSync: the daemon runs it every few minutes; results go to the dashboard and to
  phone alerts on any mismatch.

Keys: APCA_API_KEY_ID / APCA_API_SECRET_KEY in .env (paper keys). Tested with fakes
built from Alpaca's documented response shapes; the first run with your keys is the
real check, and any surprise shows on the dashboard instead of stopping the bot.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from .brokers.alpaca_paper import PAPER_HOST, assert_paper_host
from .brokers.base import BrokerSafetyError
from .indicators import ET
from .market_hours import is_trading_day, stock_close_time
from .models import AssetClass

DATA_HOST = "https://data.alpaca.markets"


def norm_symbol(sym: str) -> str:
    """BTC-USD, BTC/USD and BTCUSD all compare equal; SPY stays SPY."""
    return sym.upper().replace("-", "").replace("/", "")


class AlpacaClient:
    def __init__(self, key_id: str | None = None, secret: str | None = None, request=None,
                 base_url: str = PAPER_HOST, feed: str = "iex"):
        assert_paper_host(base_url)
        self.base_url = base_url.rstrip("/")
        self._key = key_id if key_id is not None else os.environ.get("APCA_API_KEY_ID", "")
        self._secret = secret if secret is not None else os.environ.get("APCA_API_SECRET_KEY", "")
        if request is None and not (self._key and self._secret):
            raise BrokerSafetyError("APCA_API_KEY_ID / APCA_API_SECRET_KEY are not set (see .env.example)")
        self._request = request or self._http
        self.feed = feed   # "iex" is free; "sip" needs a paid data plan

    @staticmethod
    def configured() -> bool:
        return bool(os.environ.get("APCA_API_KEY_ID") and os.environ.get("APCA_API_SECRET_KEY"))

    def _http(self, host: str, path: str, params: dict | None = None):
        url = host + path + ("?" + urllib.parse.urlencode(params) if params else "")
        req = urllib.request.Request(url, headers={"APCA-API-KEY-ID": self._key, "APCA-API-SECRET-KEY": self._secret,
                                                   "User-Agent": "tradebot"})
        try:
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read() or b"{}")
        except urllib.error.HTTPError as e:   # Alpaca's message, never the keys
            raise RuntimeError(f"Alpaca GET {path}: HTTP {e.code} {e.read()[:200]!r}") from None

    # --- trading API (read-only) ---------------------------------------------
    def account(self) -> dict:
        return self._request(self.base_url, "/v2/account")

    def positions(self) -> list:
        return self._request(self.base_url, "/v2/positions")

    def clock(self) -> dict:
        return self._request(self.base_url, "/v2/clock")

    def calendar(self, start: date, end: date) -> list:
        return self._request(self.base_url, "/v2/calendar", {"start": start.isoformat(), "end": end.isoformat()})

    # --- market data -------------------------------------------------------------
    def stock_daily_closes(self, symbol: str, days: int = 400) -> list[tuple[str, float]]:
        """Split- and dividend-adjusted daily closes as (ET date, close), oldest first."""
        return [(d, c) for d, _h, _l, c in self.stock_daily_bars(symbol, days)]

    def stock_daily_bars(self, symbol: str, days: int = 400) -> list[tuple[str, float, float, float]]:
        """Split- and dividend-adjusted daily (ET date, high, low, close), oldest first."""
        start = (datetime.now(timezone.utc) - timedelta(days=days)).date().isoformat()
        params = {"timeframe": "1Day", "start": start, "adjustment": "all", "feed": self.feed, "limit": 10000}
        out, token = [], None
        for _ in range(10):   # pagination guard
            if token:
                params["page_token"] = token
            data = self._request(DATA_HOST, f"/v2/stocks/{urllib.parse.quote(symbol)}/bars", params)
            for b in data.get("bars") or []:
                ts = datetime.fromisoformat(b["t"].replace("Z", "+00:00"))
                out.append((ts.astimezone(ET).date().isoformat(), float(b.get("h", b["c"])), float(b.get("l", b["c"])), float(b["c"])))
            token = data.get("next_page_token")
            if not token:
                break
        return sorted(set(out))

    def stock_intraday_bars(self, symbol: str, minutes: int = 5, days: int = 5) -> list[dict]:
        """Raw intraday bars (IEX feed on the free plan: real prices, partial volume), oldest first."""
        start = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat(timespec="seconds").replace("+00:00", "Z")
        params = {"timeframe": f"{minutes}Min", "start": start, "adjustment": "raw", "feed": self.feed, "limit": 10000}
        out, token = [], None
        for _ in range(10):   # pagination guard
            if token:
                params["page_token"] = token
            data = self._request(DATA_HOST, f"/v2/stocks/{urllib.parse.quote(symbol)}/bars", params)
            out.extend(data.get("bars") or [])
            token = data.get("next_page_token")
            if not token:
                break
        return out

    def stock_latest_price(self, symbol: str) -> float:
        data = self._request(DATA_HOST, f"/v2/stocks/{urllib.parse.quote(symbol)}/trades/latest", {"feed": self.feed})
        return float(data["trade"]["p"])


class AlpacaMarketData:
    """Stocks from Alpaca, crypto from Coinbase's public candles."""

    def __init__(self, client: AlpacaClient | None = None, crypto=None):
        self.client = client or AlpacaClient()
        if crypto is None:
            from .data.coinbase_public import CoinbasePublicData
            crypto = CoinbasePublicData()
        self.crypto = crypto

    def daily_closes(self, symbol, asset_class):
        if asset_class is AssetClass.CRYPTO:
            return [(b.ts.date().isoformat(), b.close) for b in self.crypto.bars(symbol, 1440, 349)]
        rows = self.client.stock_daily_closes(symbol)
        now = datetime.now(ET)
        today = now.date().isoformat()
        # While the session is running, today's bar is not a completed close.
        session_over = not is_trading_day(now.date()) or now.time() >= stock_close_time(now.date())
        return [r for r in rows if r[0] < today or session_over]

    def quote(self, symbol, asset_class):
        if asset_class is AssetClass.CRYPTO:
            return self.crypto.last_price(symbol)
        return self.client.stock_latest_price(symbol)


def reconcile(journal, accounts: list[str], positions: list[dict]) -> list[dict]:
    """Compare the bot's open quantities (all `accounts` that trade at Alpaca) with Alpaca's.

    Crypto tolerance is 1% because Alpaca takes crypto fees out of the coins bought.
    """
    mine: dict[str, float] = {}
    for acct in accounts:
        for t in journal.open_trades(acct):
            k = norm_symbol(t["symbol"])
            mine[k] = mine.get(k, 0.0) + float(t["remaining_qty"])
    theirs = {norm_symbol(p["symbol"]): float(p.get("qty") or 0) for p in positions}
    out = []
    for sym in sorted(set(mine) | set(theirs)):
        a, b = mine.get(sym, 0.0), theirs.get(sym, 0.0)
        crypto = sym.endswith("USD") and len(sym) > 3 and sym not in ("USD",)
        tol = max(1e-6, 0.01 * max(abs(a), abs(b))) if crypto else 1e-9
        out.append({"symbol": sym, "bot_qty": round(a, 8), "broker_qty": round(b, 8), "ok": abs(a - b) <= tol})
    return out


class AlpacaSync:
    """Read-only checks of the Alpaca paper account, run from the daemon's main loop."""

    def __init__(self, client: AlpacaClient, journal, accounts: list[str], every_seconds: float = 300,
                 clock=time.monotonic):
        self.client = client
        self.journal = journal
        self.accounts = accounts
        self.every = every_seconds
        self._clock = clock
        self._last = -1e18
        self._calendar_checked: str | None = None
        self.state: dict = {"enabled": True, "checked": None, "error": None}

    def due(self) -> bool:
        return self._clock() - self._last >= self.every

    def run(self, now: datetime) -> list[str]:
        """Returns problems to alert on (empty when all is well)."""
        self._last = self._clock()
        problems = []
        try:
            acct = self.client.account()
            pos = self.client.positions()
            clk = self.client.clock()
        except Exception as e:
            self.state.update(error=str(e)[:300], checked=now.isoformat())
            return [f"Alpaca check failed: {str(e)[:150]}"]
        rec = reconcile(self.journal, self.accounts, pos)
        bad = [r for r in rec if not r["ok"]]
        for r in bad:
            problems.append(f"position mismatch {r['symbol']}: bot {r['bot_qty']:g}, Alpaca {r['broker_qty']:g}")
        if acct.get("trading_blocked") or acct.get("account_blocked"):
            problems.append("Alpaca says the account is blocked from trading")
        self.state.update(
            error=None, checked=now.isoformat(),
            account={k: acct.get(k) for k in ("status", "equity", "cash", "buying_power", "last_equity",
                                              "trading_blocked", "crypto_status", "pattern_day_trader")},
            positions=[{k: p.get(k) for k in ("symbol", "qty", "avg_entry_price", "current_price",
                                               "market_value", "unrealized_pl")} for p in pos],
            reconcile=rec, clock=clk,
        )
        today = now.astimezone(ET).date().isoformat()
        if self._calendar_checked != today:
            self._calendar_checked = today
            problems += self.check_calendar(now.astimezone(ET).date())
        return problems

    def check_calendar(self, start: date, days: int = 60) -> list[str]:
        """Our rule-based NYSE calendar vs Alpaca's official one."""
        try:
            cal = self.client.calendar(start, start + timedelta(days=days))
        except Exception as e:
            return [f"Alpaca calendar check failed: {str(e)[:150]}"]
        theirs = {c["date"]: c.get("close", "16:00")[:5] for c in cal}
        diffs = []
        d = start
        while d <= start + timedelta(days=days):
            ours_open = is_trading_day(d)
            k = d.isoformat()
            if ours_open != (k in theirs):
                diffs.append(f"{k}: bot says {'open' if ours_open else 'closed'}, Alpaca says "
                             f"{'open' if k in theirs else 'closed'}")
            elif ours_open and stock_close_time(d).strftime("%H:%M") != theirs[k]:
                diffs.append(f"{k}: bot closes {stock_close_time(d):%H:%M}, Alpaca {theirs[k]}")
            d += timedelta(days=1)
        self.state["calendar_diffs"] = diffs
        return [f"market calendar differs from Alpaca: {x}" for x in diffs[:3]]
