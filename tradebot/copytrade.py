"""Copy trading, setup K: follow chosen Hyperliquid traders' *new longs*, paper only.

Hyperliquid's public info API shows any address's open positions (no account or key needed).
The daemon polls the followed addresses (COPY_ADDRESSES, or "auto" = the leaderboard's most
consistently profitable accounts, refreshed daily). When a leader opens a long in a coin the
bot trades (TRADEBOT_CRYPTO_COINS), the bot makes its own trade idea:

    setup  "K: copy 0x8af7..fa05"  (one journal row per leader, so `journal stats` ranks them)
    entry  the current Coinbase price
    stop   1.5 x the 1-hour ATR, kept between 1% and 4% below entry
    target 2R (explore widens it to 2R after fees, like B/F/I)

It goes through the same RiskManager, limits, kill switch and pause as every other setup.
When the leader closes (or flips short), the copy is closed at the market. Leaders' shorts,
leverage and size are ignored. Positions a leader already holds when the bot starts are not
copied: only longs opened after the first look count.
"""
from __future__ import annotations

import json
import os
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Callable, Iterable

from .indicators import atr
from .models import AssetClass, Signal

HL_INFO = "https://api.hyperliquid.xyz/info"
HL_LEADERBOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
UA = {"User-Agent": "tradebot/0.1", "Content-Type": "application/json"}


def short(addr: str) -> str:
    return f"{addr[:6]}..{addr[-4:]}"


def label(addr: str) -> str:
    return f"K: copy {short(addr.lower())}"


class Hyperliquid:
    """Read-only Hyperliquid public data. `post`/`get` are injectable for tests."""

    def __init__(self, post: Callable[[dict], object] | None = None, get: Callable[[str], object] | None = None,
                 timeout: float = 15.0):
        self.timeout = timeout
        self._post = post or self._http_post
        self._get = get or self._http_get

    def _http_post(self, body: dict):
        req = urllib.request.Request(HL_INFO, data=json.dumps(body).encode(), headers=UA)
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            return json.load(r)

    def _http_get(self, url: str):
        with urllib.request.urlopen(urllib.request.Request(url, headers=UA), timeout=60) as r:
            return json.load(r)

    def positions(self, addr: str) -> tuple[float, dict[str, tuple[float, float]]]:
        """(perp account value, {coin: (signed size, position value $)})."""
        d = self._post({"type": "clearinghouseState", "user": addr})
        acct = float((d.get("marginSummary") or {}).get("accountValue") or 0)
        out = {}
        for p in d.get("assetPositions") or []:
            q = p.get("position") or {}
            if q.get("coin"):
                out[q["coin"]] = (float(q.get("szi") or 0), abs(float(q.get("positionValue") or 0)))
        return acct, out

    def leaderboard(self) -> list[dict]:
        d = self._get(HL_LEADERBOARD)
        return d.get("leaderboardRows", []) if isinstance(d, dict) else d


def pick_leaders(rows: Iterable[dict], n: int = 10, min_account: float = 250_000,
                 min_alltime_pnl: float = 250_000, turnover: tuple[float, float] = (0.5, 30.0)) -> list[str]:
    """Most consistently profitable accounts: profitable all-time, this month and this week, big
    enough to matter, and not a market maker (monthly volume between 0.5x and 30x the account).
    Ranked by all-time profit, which rewards staying power over one lucky month."""
    picks = []
    for r in rows:
        try:
            av = float(r["accountValue"])
            w = {k: v for k, v in r["windowPerformances"]}
            at, mo, wk = float(w["allTime"]["pnl"]), float(w["month"]["pnl"]), float(w["week"]["pnl"])
            turn = float(w["month"]["vlm"]) / av if av else 0
        except (KeyError, TypeError, ValueError):
            continue
        if av >= min_account and at >= min_alltime_pnl and mo > 0 and wk >= 0 and turnover[0] <= turn <= turnover[1]:
            picks.append((at, r["ethAddress"].lower()))
    return [a for _, a in sorted(picks, reverse=True)[:n]]


@dataclass
class CopyEvent:
    kind: str      # "open" | "close"
    addr: str
    symbol: str    # Coinbase product, e.g. "BTC-USD"


class CopyWatcher:
    """Turns successive position snapshots into open/close events for coins the bot trades."""

    def __init__(self, client: Hyperliquid, coins: Iterable[str], min_share: float = 0.01):
        self.client = client
        self.coins = set(coins)
        self.min_share = min_share
        self.last: dict[str, dict[str, float]] = {}   # addr -> {coin: signed size}; baselined only
        self.errors: dict[str, str] = {}

    def poll(self, addresses: Iterable[str]) -> list[CopyEvent]:
        addresses = [a.lower() for a in addresses]
        for gone in set(self.last) - set(addresses):
            del self.last[gone]
        events = []
        for addr in addresses:
            try:
                acct, pos = self.client.positions(addr)
            except Exception as e:   # keep the old snapshot; try again next poll
                self.errors[addr] = repr(e)
                continue
            self.errors.pop(addr, None)
            now = {c: szi for c, (szi, _) in pos.items() if f"{c}-USD" in self.coins}
            prev = self.last.get(addr)
            self.last[addr] = now
            if prev is None:
                continue   # first look: baseline only, never copy what they already hold
            for coin, szi in now.items():
                share = pos[coin][1] / acct if acct > 0 else 0
                if szi > 0 and prev.get(coin, 0) <= 0 and share >= self.min_share:
                    events.append(CopyEvent("open", addr, f"{coin}-USD"))
            for coin, pszi in prev.items():
                if pszi > 0 and now.get(coin, 0) <= 0:
                    events.append(CopyEvent("close", addr, f"{coin}-USD"))
        return events


def copy_signal(symbol: str, addr: str, entry: float, hourly_bars, now: datetime) -> Signal:
    a = [x for x in atr(hourly_bars, 14) if x] if hourly_bars else []
    dist = 1.5 * a[-1] if a else 0.02 * entry
    dist = min(max(dist, 0.01 * entry), 0.04 * entry)
    return Signal(symbol, AssetClass.CRYPTO, label(addr), entry=entry, stop=entry - dist,
                  target2=entry + 2 * dist, ts=now, time_stop_hours=72,
                  reason=f"{short(addr)} opened a {symbol[:-4]} long on Hyperliquid")


class CopyTrader:
    """Runs inside the daemon loop: poll leaders, submit copies, close copies when leaders close."""

    def __init__(self, gw, client: Hyperliquid, coins: Iterable[str], addresses: str,
                 quote: Callable[[str], float], bars: Callable[[str, int, int], list],
                 top_n: int = 10, poll_seconds: float = 60, min_share: float = 0.01,
                 log: Callable[[str], None] = print):
        self.gw, self.client, self.quote, self.bars, self.log = gw, client, quote, bars, log
        self.auto = addresses.strip().lower() == "auto"
        self.fixed = [] if self.auto else [a.strip().lower() for a in addresses.split(",") if a.strip()]
        self.top_n, self.poll_seconds = top_n, poll_seconds
        self.watcher = CopyWatcher(client, coins, min_share)
        self._leaders: list[str] = []
        self._picked_at: datetime | None = None
        self._polled_at: datetime | None = None

    @classmethod
    def from_env(cls, gw, coins, quote, bars, log=print) -> "CopyTrader | None":
        addrs = os.environ.get("COPY_ADDRESSES", "").strip()
        if not addrs:
            return None
        num = lambda k, d: float(os.environ.get(k, "") or d)
        return cls(gw, Hyperliquid(), coins, addrs, quote, bars, top_n=int(num("COPY_TOP_N", 10)),
                   poll_seconds=num("COPY_POLL_SECONDS", 60), min_share=num("COPY_MIN_SHARE", 0.01), log=log)

    def leaders(self, now: datetime) -> list[str]:
        if not self.auto:
            return self.fixed
        if self._picked_at is None or now - self._picked_at >= timedelta(hours=24):
            try:
                picked = pick_leaders(self.client.leaderboard(), self.top_n)
                if picked:
                    if picked != self._leaders:
                        self.log("copy trading: following " + ", ".join(short(a) for a in picked))
                    self._leaders = picked
                self._picked_at = now
            except Exception as e:
                self.log(f"copy trading: leaderboard refresh failed ({e!r}); keeping {len(self._leaders)} leaders")
                self._picked_at = now - timedelta(hours=23)   # retry in an hour
        return self._leaders

    def step(self, now: datetime, paused: str | None = None) -> list[str]:
        if self._polled_at and (now - self._polled_at).total_seconds() < self.poll_seconds:
            return []
        self._polled_at = now
        out = []
        for ev in self.watcher.poll(self.leaders(now)):
            who = f"copy {short(ev.addr)}"
            if ev.kind == "close":
                for t in self.gw.journal.open_trades(self.gw.account):
                    if t["symbol"] == ev.symbol and t["setup"] == label(ev.addr):
                        px = self.quote(ev.symbol)
                        out.append(f"{who} closed {ev.symbol}: {self.gw.reduce(t['id'], t['remaining_qty'], px, 'leader closed', now)}")
                continue
            if paused:
                out.append(f"{who} opened {ev.symbol}: not copied, bot is paused")
                continue
            try:
                sig = copy_signal(ev.symbol, ev.addr, self.quote(ev.symbol), self.bars(ev.symbol, 60, 60), now)
            except Exception as e:
                out.append(f"{who} opened {ev.symbol}: no price, not copied ({e!r})")
                continue
            out.append(f"{who} opened {ev.symbol}: {self.gw.submit(sig, now, who=who)}")
        return out
