"""Market scout: a watch-only side bot that finds what is moving, so Matthew can trade by hand.

It never places orders. Each scan builds one ranked watchlist from public or read-only data:

  stocks   Alpaca screener (top gainers, losers, most active) + snapshots: % change, gap,
           volume pace vs yesterday, and the last 24 h of headlines (Alpaca news, Benzinga)
  crypto   Coinbase public products: 24 h % change and dollar volume, thin pairs skipped
  futures  market context only (ES, NQ, CL, GC, ...), from yfinance if it is installed
  smart $  what the most consistently profitable Hyperliquid accounts hold right now
           (same leader filter as setup K): how many are long or short each coin

Outputs: a terminal table, an HTML page (served by the daemon at /scout), a TradingView
watchlist file (Watchlist menu > Import list), and Discord/ntfy alerts when something new
enters the list. Every score shows its reasons, so you can see *why* a symbol is there.

    tradebot scout                     # one scan of everything
    tradebot scout stocks --top 15     # stocks only
    tradebot scout --watch 5           # rescan every 5 minutes, alert on new names
"""
from __future__ import annotations

import html
import json
import os
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Iterable

from .indicators import ET

UTC = timezone.utc
COINBASE_PRODUCTS = "https://api.coinbase.com/api/v3/brokerage/market/products?product_type=SPOT"
STABLECOINS = {"USDT", "USDC", "DAI", "PYUSD", "EURC", "USDS", "GUSD", "TUSD", "FDUSD", "USDE", "RLUSD", "PAX", "BUSD"}

# Futures shown for context: yfinance symbol -> (name, TradingView symbol)
FUTURES = {
    "ES=F": ("S&P 500 e-mini", "CME_MINI:ES1!"),
    "NQ=F": ("Nasdaq 100 e-mini", "CME_MINI:NQ1!"),
    "YM=F": ("Dow e-mini", "CBOT_MINI:YM1!"),
    "RTY=F": ("Russell 2000 e-mini", "CME_MINI:RTY1!"),
    "CL=F": ("Crude oil", "NYMEX:CL1!"),
    "GC=F": ("Gold", "COMEX:GC1!"),
    "BTC=F": ("Bitcoin (CME)", "CME:BTC1!"),
    "^VIX": ("VIX fear gauge", "CBOE:VIX"),
}
# Alpaca asset exchange -> TradingView prefix
TV_EXCHANGE = {"NASDAQ": "NASDAQ", "NYSE": "NYSE", "ARCA": "AMEX", "AMEX": "AMEX", "BATS": "CBOE", "NYSEARCA": "AMEX"}


@dataclass
class Headline:
    time: str
    headline: str
    source: str
    url: str


@dataclass
class Mover:
    symbol: str
    asset: str                    # "stock" | "crypto"
    price: float
    change_pct: float             # vs previous close (stocks) or 24 h ago (crypto)
    volume_usd: float = 0.0       # today's dollar volume on the feed (stocks: IEX share only)
    gap_pct: float | None = None  # today's open vs previous close (stocks)
    rvol: float | None = None     # volume pace vs yesterday at this time of day (stocks); 24 h volume change (crypto)
    lists: list[str] = field(default_factory=list)   # "gainer", "loser", "active"
    news: list[Headline] = field(default_factory=list)
    smart: str = ""               # Hyperliquid leaders' positioning, crypto only
    score: float = 0.0
    reasons: list[str] = field(default_factory=list)
    tv: str = ""                  # TradingView symbol, e.g. NASDAQ:AAPL


@dataclass
class Report:
    at: datetime
    stocks: list[Mover] = field(default_factory=list)
    crypto: list[Mover] = field(default_factory=list)
    futures: list[dict] = field(default_factory=list)
    smart_money: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)   # what was skipped and why

    def to_json(self) -> str:
        return json.dumps(asdict(self), default=str, indent=1)


# --- helpers ------------------------------------------------------------------------------
def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "tradebot-scout/0.1"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read())


def _f(x, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


def session_fraction(now: datetime) -> float | None:
    """Share of the regular stock session (9:30-16:00 ET) that has passed; None outside it."""
    et = now.astimezone(ET)
    start = et.replace(hour=9, minute=30, second=0, microsecond=0)
    frac = (et - start).total_seconds() / (6.5 * 3600)
    return None if frac <= 0 or frac >= 1 or et.weekday() >= 5 else frac


# --- stocks -------------------------------------------------------------------------------
class StockSource:
    """Alpaca market data, read-only. `client` is an AlpacaClient (or a fake with ._request)."""

    def __init__(self, client):
        from .alpaca import DATA_HOST
        self.client, self.data = client, DATA_HOST
        self._exchanges: dict[str, str] = {}
        self._exchanges_at = 0.0

    def _req(self, host, path, params=None):
        return self.client._request(host, path, params)

    def candidates(self, top: int) -> dict[str, set[str]]:
        movers = self._req(self.data, "/v1beta1/screener/stocks/movers", {"top": min(max(top, 1), 50)})
        actives = self._req(self.data, "/v1beta1/screener/stocks/most-actives", {"by": "volume", "top": min(top * 2, 100)})
        out: dict[str, set[str]] = {}
        for key, tag in (("gainers", "gainer"), ("losers", "loser")):
            for m in movers.get(key, []) or []:
                out.setdefault(m.get("symbol", ""), set()).add(tag)
        for m in actives.get("most_actives", []) or []:
            out.setdefault(m.get("symbol", ""), set()).add("active")
        # warrants, units, rights (ABCDW, ABCDU) and odd symbols are not day-tradeable for us
        return {s: t for s, t in out.items() if s and s.isalpha() and len(s) <= 5}

    def snapshots(self, symbols: list[str]) -> dict:
        out = {}
        for i in range(0, len(symbols), 100):
            chunk = symbols[i:i + 100]
            out.update(self._req(self.data, "/v2/stocks/snapshots",
                                 {"symbols": ",".join(chunk), "feed": getattr(self.client, "feed", "iex")}) or {})
        return out

    def news(self, symbols: list[str], hours: float = 24, now: datetime | None = None) -> dict[str, list[Headline]]:
        now = now or datetime.now(UTC)
        out: dict[str, list[Headline]] = {}
        start = (now - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for i in range(0, len(symbols), 40):
            d = self._req(self.data, "/v1beta1/news", {"symbols": ",".join(symbols[i:i + 40]), "start": start,
                                                     "limit": 50, "sort": "desc", "exclude_contentless": "false"})
            for n in d.get("news", []) or []:
                h = Headline(n.get("created_at", ""), n.get("headline", ""), n.get("source", ""), n.get("url", ""))
                for s in n.get("symbols", []) or []:
                    out.setdefault(s, [])
                    if len(out[s]) < 5 and h.headline not in [x.headline for x in out[s]]:
                        out[s].append(h)
        return out

    def exchanges(self) -> dict[str, str]:
        if not self._exchanges or time.time() - self._exchanges_at > 86400:
            try:
                assets = self._req(self.client.base_url, "/v2/assets", {"status": "active", "asset_class": "us_equity"})
                self._exchanges = {a["symbol"]: a.get("exchange", "") for a in assets or [] if a.get("symbol")}
                self._exchanges_at = time.time()
            except Exception:
                pass   # TradingView prefixes are a convenience; the scan still works
        return self._exchanges


def stock_movers(src: StockSource, now: datetime, top: int = 20, min_price: float = 2.0,
                 max_price: float = 1000.0, news: bool = True) -> tuple[list[Mover], list[str]]:
    notes = []
    cands = src.candidates(top)
    snaps = src.snapshots(sorted(cands))
    today = now.astimezone(ET).date().isoformat()
    frac = session_fraction(now)
    out = []
    for sym, tags in cands.items():
        s = snaps.get(sym) or {}
        day, prev = s.get("dailyBar") or {}, s.get("prevDailyBar") or {}
        price = _f((s.get("latestTrade") or {}).get("p")) or _f(day.get("c"))
        if not price:
            continue
        day_is_today = str(day.get("t", ""))[:10] == today
        prev_close = _f(prev.get("c")) if day_is_today else _f(day.get("c"))
        if not prev_close:
            continue
        m = Mover(sym, "stock", price, (price / prev_close - 1) * 100, lists=sorted(tags))
        if day_is_today:
            m.gap_pct = (_f(day.get("o")) / prev_close - 1) * 100 if _f(day.get("o")) else None
            m.volume_usd = _f(day.get("v")) * price
            if frac and _f(prev.get("v")):
                m.rvol = _f(day.get("v")) / (_f(prev.get("v")) * frac)
        if not (min_price <= price <= max_price):
            continue
        out.append(m)
    if frac is None:
        notes.append("stock market is closed: % change is vs the last close; volume pace starts at 9:30 ET")
    if news and out:
        try:
            got = src.news([m.symbol for m in out], now=now)
            for m in out:
                m.news = got.get(m.symbol, [])
        except Exception as e:
            notes.append(f"news unavailable ({str(e)[:120]})")
    ex = src.exchanges()
    for m in out:
        prefix = TV_EXCHANGE.get(ex.get(m.symbol, ""), "")
        m.tv = f"{prefix}:{m.symbol}" if prefix else m.symbol   # bare = TradingView guesses the exchange
        score_stock(m)
    out.sort(key=lambda m: m.score, reverse=True)
    return out[:top], notes


def score_stock(m: Mover) -> None:
    """'In play' score: big move, unusual volume and a fresh catalyst, each with its reason."""
    score, why = 0.0, []
    move = abs(m.change_pct)
    score += min(move, 25)
    why.append(f"{'up' if m.change_pct >= 0 else 'down'} {move:.1f}%")
    if m.gap_pct is not None and abs(m.gap_pct) >= 2:
        score += min(abs(m.gap_pct), 15) * 0.5
        why.append(f"gapped {m.gap_pct:+.1f}%")
    if m.rvol is not None:
        score += min(m.rvol, 6) * 4
        if m.rvol >= 1.5:
            why.append(f"volume {m.rvol:.1f}x normal pace")
    if m.news:
        score += 8
        why.append(f"{len(m.news)} headline{'s' * (len(m.news) > 1)} in 24 h")
    elif move >= 5:
        why.append("no headline found: check why before trading it")
    if "active" in m.lists:
        score += 3
        why.append("most active by volume")
    m.score, m.reasons = round(score, 1), why


# --- crypto -------------------------------------------------------------------------------
def crypto_movers(fetch: Callable[[str], dict] = _get_json, top: int = 15,
                  min_volume_usd: float = 5_000_000) -> tuple[list[Mover], set[str]]:
    """(top movers by score, every tradable Coinbase USD pair)."""
    out, tradable = [], set()
    for p in fetch(COINBASE_PRODUCTS).get("products", []) or []:
        base = str(p.get("base_currency_id", "")).upper()
        if (p.get("quote_currency_id") != "USD" or base in STABLECOINS or p.get("status") != "online"
                or p.get("trading_disabled") or p.get("is_disabled") or p.get("view_only")):
            continue
        tradable.add(p["product_id"])
        vol = _f(p.get("approximate_quote_24h_volume"))
        price = _f(p.get("price"))
        if vol < min_volume_usd or not price:
            continue
        vchg = p.get("volume_percentage_change_24h")
        m = Mover(p["product_id"], "crypto", price, _f(p.get("price_percentage_change_24h")), volume_usd=vol,
                  rvol=_f(vchg) if vchg not in (None, "") else None, tv=f"COINBASE:{base}USD")
        score_crypto(m)
        out.append(m)
    out.sort(key=lambda m: m.score, reverse=True)
    return out[:top], tradable


def score_crypto(m: Mover) -> None:
    score, why = 0.0, []
    move = abs(m.change_pct)
    score += min(move, 30)
    why.append(f"{'up' if m.change_pct >= 0 else 'down'} {move:.1f}% in 24 h")
    if m.rvol is not None and m.rvol >= 50:   # Coinbase reports the volume change in percent
        score += min(m.rvol / 25, 12)
        why.append(f"volume +{m.rvol:.0f}% vs the day before")
    if m.volume_usd >= 100e6:
        score += 3
    why.append(f"${m.volume_usd / 1e6:,.0f}M traded")
    m.score, m.reasons = round(score, 1), why


# --- futures (context only) -----------------------------------------------------------------
def futures_context(download=None) -> tuple[list[dict], str | None]:
    """Last price and day change for index, oil, gold and BTC futures. Needs the [stocks] extra."""
    if download is None:
        try:
            import yfinance as yf
        except ImportError:
            return [], "futures need yfinance: pip install -e \".[stocks]\""

        def download(sym):
            df = yf.Ticker(sym).history(period="5d", interval="1d")
            return [float(x) for x in df["Close"].dropna().tolist()]
    out = []
    for sym, (name, tv) in FUTURES.items():
        try:
            closes = download(sym)
            if len(closes) >= 2:
                out.append({"symbol": sym, "name": name, "tv": tv, "price": closes[-1],
                            "change_pct": (closes[-1] / closes[-2] - 1) * 100})
        except Exception:
            continue
    return out, None if out else "futures data unavailable right now"


# --- smart money (Hyperliquid leaders) ----------------------------------------------------
def smart_money(hl=None, top_n: int = 10, tradable: Iterable[str] = ()) -> list[dict]:
    """Per coin: how many of the leaderboard's consistent winners are long or short, and how big."""
    from .copytrade import Hyperliquid, pick_leaders
    hl = hl or Hyperliquid()
    tradable = set(tradable)
    agg: dict[str, dict] = {}
    for addr in pick_leaders(hl.leaderboard(), top_n):
        try:
            acct, pos = hl.positions(addr)
        except Exception:
            continue
        for coin, (szi, value) in pos.items():
            if not szi:
                continue
            a = agg.setdefault(coin, {"coin": coin, "longs": 0, "shorts": 0, "long_usd": 0.0, "short_usd": 0.0})
            side = "long" if szi > 0 else "short"
            a[side + "s"] += 1
            a[side + "_usd"] += value
    rows = []
    for a in agg.values():
        a["leaders"] = a["longs"] + a["shorts"]
        a["lean"] = ("long" if a["longs"] > a["shorts"] else "short" if a["shorts"] > a["longs"] else "split")
        a["on_coinbase"] = f"{a['coin']}-USD" in tradable
        rows.append(a)
    rows.sort(key=lambda a: (a["leaders"], a["long_usd"] + a["short_usd"]), reverse=True)
    return rows


# --- the scan -----------------------------------------------------------------------------
class Scout:
    def __init__(self, stocks: StockSource | None = None, crypto_fetch=_get_json, hl=None,
                 futures_download=None, top: int = 15, min_price: float = 2.0, max_price: float = 1000.0,
                 min_crypto_volume: float = 5_000_000, smart_top_n: int = 10):
        self.stocks, self.crypto_fetch, self.hl = stocks, crypto_fetch, hl
        self.futures_download = futures_download
        self.top, self.min_price, self.max_price = top, min_price, max_price
        self.min_crypto_volume, self.smart_top_n = min_crypto_volume, smart_top_n

    @classmethod
    def from_env(cls, top: int = 15) -> "Scout":
        from .alpaca import AlpacaClient
        stocks = StockSource(AlpacaClient()) if AlpacaClient.configured() else None
        num = lambda k, d: float(os.environ.get(k, "") or d)
        return cls(stocks, top=top, min_price=num("SCOUT_MIN_PRICE", 2), max_price=num("SCOUT_MAX_PRICE", 1000),
                   min_crypto_volume=num("CRYPTO_MIN_VOLUME_USD", 5_000_000))

    def scan(self, what: str = "all", now: datetime | None = None, news: bool = True) -> Report:
        now = now or datetime.now(UTC)
        r = Report(now)
        if what in ("all", "stocks"):
            if self.stocks is None:
                r.notes.append("stocks skipped: set APCA_API_KEY_ID / APCA_API_SECRET_KEY (free Alpaca paper keys)")
            else:
                try:
                    r.stocks, notes = stock_movers(self.stocks, now, self.top, self.min_price, self.max_price, news)
                    r.notes += notes
                except Exception as e:
                    r.notes.append(f"stocks failed: {str(e)[:160]}")
        if what in ("all", "crypto"):
            tradable: set[str] = set()
            try:
                r.crypto, tradable = crypto_movers(self.crypto_fetch, self.top, self.min_crypto_volume)
            except Exception as e:
                r.notes.append(f"crypto failed: {str(e)[:160]}")
            if r.crypto and news and self.stocks is not None:
                try:   # Alpaca news tags crypto as BTCUSD
                    got = self.stocks.news([m.symbol.replace("-", "") for m in r.crypto], now=now)
                    for m in r.crypto:
                        m.news = got.get(m.symbol.replace("-", ""), [])
                except Exception:
                    pass
            try:
                r.smart_money = smart_money(self.hl, self.smart_top_n, tradable)[:15]
                by = {f"{a['coin']}-USD": a for a in r.smart_money}
                for m in r.crypto:
                    a = by.get(m.symbol)
                    if a:
                        m.smart = f"{a['longs']} long / {a['shorts']} short"
                        m.reasons.append(f"top traders: {m.smart}")
            except Exception as e:
                r.notes.append(f"smart money unavailable ({str(e)[:120]})")
        if what in ("all", "futures"):
            r.futures, note = futures_context(self.futures_download)
            if note:
                r.notes.append(note)
        return r


# --- output -------------------------------------------------------------------------------
def _fmt_price(p: float) -> str:
    return f"{p:,.2f}" if p >= 1 else f"{p:.4g}"


def to_text(r: Report) -> str:
    lines = [f"Market scout  {r.at.astimezone(ET):%a %b %d %H:%M} ET   (watch-only: no orders)"]
    if r.futures:
        lines.append("\nCONTEXT  " + "   ".join(f"{f['name']} {f['change_pct']:+.1f}%" for f in r.futures))
    for title, rows in (("STOCKS IN PLAY", r.stocks), ("CRYPTO MOVERS (Coinbase)", r.crypto)):
        if not rows:
            continue
        lines.append(f"\n{title}")
        lines.append(f"{'#':>2} {'symbol':<10} {'price':>10} {'chg%':>7} {'score':>6}  why")
        for i, m in enumerate(rows, 1):
            lines.append(f"{i:>2} {m.symbol:<10} {_fmt_price(m.price):>10} {m.change_pct:>+7.1f} {m.score:>6.1f}  "
                         + "; ".join(m.reasons))
            for h in m.news[:2]:
                lines.append(f"{'':>21}- {h.headline[:110]} ({h.source})")
    if r.smart_money:
        lines.append("\nSMART MONEY (Hyperliquid leaders' open positions)")
        for a in r.smart_money[:10]:
            lines.append(f"   {a['coin']:<8} {a['longs']} long / {a['shorts']} short  "
                         f"(${(a['long_usd'] + a['short_usd']) / 1e6:,.1f}M){'  on Coinbase' if a['on_coinbase'] else ''}")
    for n in r.notes:
        lines.append(f"note: {n}")
    return "\n".join(lines)


def tradingview_watchlist(r: Report) -> str:
    """TradingView import format: comma-separated EXCHANGE:SYMBOL, ### starts a section."""
    parts = []
    for title, syms in (("STOCKS IN PLAY", [m.tv for m in r.stocks if ":" in m.tv]),
                        ("CRYPTO MOVERS", [m.tv for m in r.crypto]),
                        ("FUTURES", [f["tv"] for f in r.futures])):
        if syms:
            parts.append(f"###{title}," + ",".join(syms))
    return ",".join(parts)


def to_html(r: Report, refresh_seconds: int = 60) -> str:
    e = html.escape

    def tv_link(tv: str, label: str) -> str:
        if not tv:
            return e(label)
        return f'<a href="https://www.tradingview.com/chart/?symbol={e(tv)}" target="_blank" rel="noopener">{e(label)}</a>'

    def table(rows: list[Mover]) -> str:
        if not rows:
            return "<p class=muted>nothing yet</p>"
        out = ["<table><tr><th>#</th><th>symbol</th><th>price</th><th>chg</th><th>score</th><th>why / news</th></tr>"]
        for i, m in enumerate(rows, 1):
            news = "".join(
                f'<div class=news><a href="{e(h.url)}" target="_blank" rel="noopener">{e(h.headline)}</a> '
                f'<span class=muted>{e(h.source)} {e(h.time[11:16])}Z</span></div>' for h in m.news[:3]
                if h.url.startswith("https://"))
            cls = "up" if m.change_pct >= 0 else "down"
            out.append(f"<tr><td>{i}</td><td><b>{tv_link(m.tv, m.symbol)}</b></td><td>{e(_fmt_price(m.price))}</td>"
                       f"<td class={cls}>{m.change_pct:+.1f}%</td><td>{m.score:.0f}</td>"
                       f"<td>{e('; '.join(m.reasons))}{news}</td></tr>")
        return "".join(out) + "</table>"

    fut = " ".join(f'<span class="chip {"up" if f["change_pct"] >= 0 else "down"}">{tv_link(f["tv"], f["name"])} '
                   f'{f["change_pct"]:+.1f}%</span>' for f in r.futures)
    smart = "".join(f"<tr><td><b>{e(a['coin'])}</b></td><td class=up>{a['longs']}</td><td class=down>{a['shorts']}</td>"
                    f"<td>${(a['long_usd'] + a['short_usd']) / 1e6:,.1f}M</td><td>{'yes' if a['on_coinbase'] else ''}</td></tr>"
                    for a in r.smart_money)
    notes = "".join(f"<li>{e(n)}</li>" for n in r.notes)
    return f"""<!doctype html><html><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><meta http-equiv=refresh content="{refresh_seconds}">
<title>Market scout</title><style>
body{{font:14px system-ui,sans-serif;margin:0;padding:12px;background:#0f1115;color:#e6e6e6}}
h1{{font-size:18px;margin:0 0 4px}} h2{{font-size:15px;margin:18px 0 6px;color:#9db4ff}}
table{{border-collapse:collapse;width:100%}} td,th{{padding:5px 6px;border-bottom:1px solid #262a33;text-align:left;vertical-align:top}}
th{{color:#888;font-weight:500}} a{{color:#9db4ff;text-decoration:none}} .up{{color:#3fbf7f}} .down{{color:#ef5f5f}}
.muted{{color:#888}} .news{{font-size:12px;margin-top:3px}} .chip{{display:inline-block;padding:3px 8px;margin:2px;border:1px solid #262a33;border-radius:12px}}
</style></head><body>
<h1>Market scout</h1><div class=muted>{e(f"{r.at.astimezone(ET):%a %b %d, %H:%M} ET")} · watch-only, no orders · refreshes every {refresh_seconds}s · tap a symbol for its TradingView chart</div>
<h2>Market context (futures)</h2><div>{fut or '<span class=muted>not loaded</span>'}</div>
<h2>Stocks in play</h2>{table(r.stocks)}
<h2>Crypto movers (Coinbase)</h2>{table(r.crypto)}
<h2>Smart money: Hyperliquid's consistent winners, open positions</h2>
<table><tr><th>coin</th><th>long</th><th>short</th><th>size</th><th>on Coinbase</th></tr>{smart}</table>
<p class=muted>Leaders are often there by luck or leverage. Treat this as a clue to look closer, not a signal to copy.</p>
<ul class=muted>{notes}</ul></body></html>"""


def alert_text(new: list[Mover]) -> str:
    lines = ["Scout: new on the watchlist"]
    for m in new:
        lines.append(f"{m.symbol} {_fmt_price(m.price)} ({m.change_pct:+.1f}%): {'; '.join(m.reasons)}")
        if m.news:
            lines.append(f"  {m.news[0].headline[:140]}")
    return "\n".join(lines)


class Watch:
    """Remembers what was already alerted today so only newcomers ping the phone."""

    def __init__(self, notify: Callable[[str], object] | None, alert_top: int = 5, min_score: float = 20):
        self.notify, self.alert_top, self.min_score = notify, alert_top, min_score
        self.seen: set[str] = set()
        self.day = None

    def check(self, r: Report) -> list[Mover]:
        day = r.at.astimezone(ET).date()
        if day != self.day:
            self.day, self.seen = day, set()
        first = not self.seen
        top = [m for m in r.stocks[:self.alert_top] + r.crypto[:self.alert_top] if m.score >= self.min_score]
        new = [m for m in top if m.symbol not in self.seen]
        self.seen |= {m.symbol for m in top}
        if new and self.notify and not first:   # the first scan of the day is the baseline, not news
            self.notify(alert_text(new))
        return new


def write_outputs(r: Report, folder: Path) -> dict[str, Path]:
    folder.mkdir(parents=True, exist_ok=True)
    paths = {"html": folder / "scout.html", "json": folder / "scout.json", "tradingview": folder / "scout_tradingview.txt"}
    for key, text in (("html", to_html(r)), ("json", r.to_json()), ("tradingview", tradingview_watchlist(r))):
        tmp = paths[key].with_suffix(".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(paths[key])
    return paths


def output_folder() -> Path:
    """Next to the journal, so the daemon (which serves /scout) finds the same files."""
    return Path(os.environ.get("TRADEBOT_JOURNAL", "journal.db")).resolve().parent
