"""The 24/7 loop: `tradebot daemon`.

Every `interval` seconds it:
  1. drains TradingView alerts queued by the webhook and sends each through the
     day-trading gateway (full rulebook risk check),
  2. watches the stops of open trend positions with a fresh quote (crypto always,
     stocks while the market is open),
  3. makes each trend sleeve's once-a-day decision when it is due (crypto just after
     00:05 UTC, stocks 10 minutes before the close, early closes included),
  4. writes a heartbeat file and sends alerts for trades, kills and data problems.

Every failure (network, bad data, a bug in one sleeve) is caught, logged and alerted, and
the loop carries on. Nothing here can place a live order: the gateways refuse
non-paper brokers.
"""
from __future__ import annotations

import json
import os
import queue
import time
import traceback
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Protocol

from .dashboard import snapshot as dashboard_snapshot
from .gateway import OrderGateway
from .guards import PriceGuard
from .indicators import ET
from .market_hours import is_stock_market_open, is_trading_day
from .models import AssetClass, Bar, Signal
from .notify import Notifier
from .trend import HISTORY_DIR, TrendRunner, decision_session, load_history


class MarketData(Protocol):
    def daily_closes(self, symbol: str, asset_class: AssetClass) -> list[tuple[str, float]]:
        """Completed daily sessions as (YYYY-MM-DD, close), oldest first.
        Crypto days are UTC days; stock days are NYSE sessions."""

    def quote(self, symbol: str, asset_class: AssetClass) -> float:
        """Latest traded price."""


def best_market_data():
    """Alpaca for stocks when your keys are in .env (real-time), otherwise yfinance (delayed)."""
    from .alpaca import AlpacaClient, AlpacaMarketData
    if AlpacaClient.configured():
        return AlpacaMarketData()
    return LiveMarketData()


class LiveMarketData:
    """Coinbase public candles for crypto (no key); yfinance for stocks (pip install 'tradebot[stocks]')."""

    def __init__(self):
        from .data.coinbase_public import CoinbasePublicData
        self.cb = CoinbasePublicData()

    def daily_closes(self, symbol, asset_class):
        if asset_class is AssetClass.CRYPTO:
            return [(b.ts.date().isoformat(), b.close) for b in self.cb.bars(symbol, 1440, 349)]
        import yfinance as yf
        df = yf.Ticker(symbol).history(period="1y", interval="1d", auto_adjust=True)
        today = datetime.now(ET).date()
        rows = [(ts.date().isoformat(), float(r["Close"])) for ts, r in df.iterrows()]
        # During the session yfinance includes today's unfinished bar: not a completed close.
        return [r for r in rows if r[0] < today.isoformat() or not is_stock_market_open(datetime.now(timezone.utc))]

    def quote(self, symbol, asset_class):
        if asset_class is AssetClass.CRYPTO:
            return self.cb.last_price(symbol)
        from .data.stocks import stock_bars
        bars = stock_bars(symbol, minutes=1, days=1)
        if not bars:
            raise RuntimeError(f"no quote for {symbol}")
        return bars[-1].close


class DailyHistory:
    """Seeded from data/history/<SYMBOL>.csv, then kept current from MarketData."""

    def __init__(self, data: MarketData, history_dir: str | Path | None = HISTORY_DIR, retry_seconds: float = 300):
        self.data = data
        self.history_dir = history_dir
        self.retry_seconds = retry_seconds
        self.rows: dict[str, dict[str, float]] = {}
        self._last_try: dict[str, float] = {}

    def _ensure(self, symbol: str) -> dict[str, float]:
        if symbol not in self.rows:
            self.rows[symbol] = dict(load_history(symbol, self.history_dir))
        return self.rows[symbol]

    def refresh(self, symbol: str, asset_class: AssetClass, mono: float | None = None, force: bool = False) -> None:
        mono = time.monotonic() if mono is None else mono
        if not force and mono - self._last_try.get(symbol, -1e18) < self.retry_seconds:
            return
        self._last_try[symbol] = mono
        rows = self._ensure(symbol)
        for d, c in self.data.daily_closes(symbol, asset_class):   # may raise: caller handles it
            rows[d] = c

    def closes_through(self, symbol: str, day: str) -> list[float]:
        rows = self._ensure(symbol)
        return [rows[d] for d in sorted(rows) if d <= day]

    def last_date(self, symbol: str) -> str | None:
        rows = self._ensure(symbol)
        return max(rows) if rows else None


def previous_trading_day(d: date) -> date:
    d -= timedelta(days=1)
    while not is_trading_day(d):
        d -= timedelta(days=1)
    return d


class Daemon:
    def __init__(
        self,
        day_gateways: dict[AssetClass, OrderGateway],
        runners: list[TrendRunner],
        data: MarketData,
        notifier: Notifier | None = None,
        history: DailyHistory | None = None,
        alerts: queue.Queue | None = None,
        heartbeat_path: str | Path | None = "heartbeat.json",
        guard: PriceGuard | None = None,
        log: Callable[[str], None] = print,
        broker_sync=None,
        copier=None,
        desk=None,
    ):
        self.day_gateways = day_gateways
        self.runners = runners
        self.data = data
        self.notifier = notifier or Notifier("")
        self.history = history or DailyHistory(data)
        self.alerts = alerts if alerts is not None else queue.Queue()
        self.heartbeat_path = Path(heartbeat_path) if heartbeat_path else None
        self.guard = guard or PriceGuard(max_jump=0.25, confirm_ticks=3)
        self.log = log
        self.started = datetime.now(timezone.utc)
        self.last_step: datetime | None = None
        self.errors = 0
        self.warnings: list[dict] = []                # latest problems, for the dashboard
        self._snapshot: dict = {"ok": True, "started": self.started.isoformat(), "last_step": None}
        self._dashboard: dict = {"mode": "live", "heartbeat": self._snapshot, "accounts": [], "sleeves": [],
                                 "trades": [], "events": [], "equity": [], "benchmark": [], "trend_start": 0}
        self.commands: queue.Queue = queue.Queue()   # (action, reason) from the dashboard
        self.broker_sync = broker_sync                # AlpacaSync or None
        self.copier = copier                          # CopyTrader (setup K) or None
        self.desk = desk                              # ManualDesk (manual mode) or None
        self.journal = next(iter(day_gateways.values())).journal if day_gateways else (
            runners[0].gw.journal if runners else None)

    # --- helpers -------------------------------------------------------------
    def _problem(self, key: str, text: str) -> None:
        self.errors += 1
        self.warnings.append({"ts": datetime.now(timezone.utc).isoformat(), "text": text})
        del self.warnings[:-20]
        self.log(f"WARN {text}")
        self.notifier.send(f"tradebot: {text}", key=key)

    # --- pause / resume ---------------------------------------------------------
    def paused(self) -> str | None:
        """Pause reason, or None. Stored in the journal, so a restart stays paused."""
        if self.journal is None:
            return None
        for e in self.journal.events("daemon", limit=200):
            if e["kind"] == "pause":
                return json.loads(e["detail"] or "{}").get("reason") or "paused"
            if e["kind"] == "resume":
                return None
        return None

    def set_paused(self, on: bool, reason: str, now: datetime) -> str:
        if self.journal is None or bool(self.paused()) == on:
            return f"already {'paused' if on else 'running'}"
        self.journal.log_event("daemon", "pause" if on else "resume", None, {"reason": reason}, ts=now)
        msg = (f"PAUSED: {reason}. No new trades; stops are still watched." if on else f"RESUMED: {reason}")
        self.notifier.send(f"tradebot: {msg}", key=f"pause-{on}")
        return msg

    def dashboard_state(self) -> dict:
        """Thread-safe: the dashboard data built by the main loop at the last step."""
        return self._dashboard

    def apply_commands(self, now: datetime) -> list[str]:
        out = []
        while True:
            try:
                kind, arg = self.commands.get_nowait()
            except queue.Empty:
                return out
            if kind == "kill":
                for gw in list(self.day_gateways.values()) + [r.gw for r in self.runners]:
                    gw.kill(arg, now)
                out.append(f"KILL SWITCH from dashboard: {arg}")
                self.notifier.send(f"tradebot: kill switch from dashboard ({arg})", key="dash-kill")
            elif kind in ("pause", "resume"):
                out.append(self.set_paused(kind == "pause", arg, now))
            elif kind == "sync" and self.broker_sync is not None:
                self.broker_sync._last = -1e18   # run the Alpaca check on this step
            elif kind == "log" and self.desk is not None:
                msg = self.desk.log_real(arg, now)
                out.append(f"manual: {msg}")
                self.notifier.send(f"tradebot: {msg}", key=None)
            elif kind in ("take", "close") and self.desk is not None:
                msg = self.desk.take(arg, now) if kind == "take" else self.desk.close(arg, now)
                out.append(f"manual: {msg}")
                self.notifier.send(f"tradebot manual: {msg}", key=None)

    def _build_dashboard(self, now: datetime) -> None:
        closes, prices = {}, {}
        for r in self.runners:
            for sym in r.sleeves:
                closes[sym] = self.history.closes_through(sym, "9999-12-31")
                q = self.guard._s.get(f"{sym}:quote")
                if q and q.last_good:
                    prices[sym] = q.last_good
        snap = dashboard_snapshot(self.day_gateways, self.runners, closes, prices, now=now,
                                  heartbeat=self._snapshot)
        snap["paused"] = self.paused()
        snap["warnings"] = list(reversed(self.warnings))
        snap["broker"] = dict(self.broker_sync.state) if self.broker_sync is not None else {"enabled": False}
        if self.desk is not None:
            snap["manual"] = self.desk.state(now)
        self._dashboard = snap

    def snapshot(self) -> dict:
        """Thread-safe status for the webhook's /health (built by the main loop each step)."""
        return dict(self._snapshot)

    def status(self) -> dict:
        """Main thread only: reads the journal (sqlite connections stay on their own thread)."""
        return {
            "ok": True, "started": self.started.isoformat(),
            "last_step": self.last_step.isoformat() if self.last_step else None,
            "errors": self.errors, "queued_alerts": self.alerts.qsize(), "paused": self.paused(),
            "trend_positions": {r.gw.account: [t["symbol"] for t in r.gw.journal.open_trades(r.gw.account)]
                                for r in self.runners},
        }

    # --- 1. TradingView alerts ---------------------------------------------
    def drain_alerts(self, now: datetime) -> list[str]:
        out = []
        while True:
            try:
                sig: Signal = self.alerts.get_nowait()
            except queue.Empty:
                return out
            gw = self.day_gateways.get(sig.asset_class)
            if self.paused():
                out.append(f"alert {sig.symbol} {sig.setup}: ignored, bot is paused")
                continue
            if gw is None:
                out.append(f"{sig.symbol}: no {sig.asset_class.value} account configured")
                continue
            d = gw.submit(sig, now, who="TradingView alert")
            msg = f"alert {sig.symbol} {sig.setup}: {d}"
            out.append(msg)   # step() logs everything in `out`
            if not d.approved:
                self.notifier.send(f"tradebot: {msg}", key=f"alert-block-{sig.symbol}")

    # --- 2 + 3. trend sleeves -------------------------------------------------
    def _quote(self, symbol: str, ac: AssetClass, now: datetime) -> float | None:
        px, why = self.guard.check(f"{symbol}:quote", self.data.quote(symbol, ac), now)
        if px is None:
            self._problem(f"quote-{symbol}", f"{symbol} quote not used: {why}")
        return px

    def watch_stops(self, runner: TrendRunner, now: datetime) -> list[str]:
        out = []
        for t in runner.gw.journal.open_trades(runner.gw.account):
            ac = AssetClass(t["asset_class"])
            if ac is AssetClass.STOCK and not is_stock_market_open(now):
                continue
            px = self._quote(t["symbol"], ac, now)
            if px is not None:
                out += runner.gw.on_bar(t["symbol"], Bar(now, px, px, px, px, 0.0), now)
        return out

    def decide_due(self, runner: TrendRunner, now: datetime) -> list[str]:
        out = []
        if self.paused():
            return out   # decisions resume (and catch up) after resume
        for sym, sleeve in runner.sleeves.items():
            ac = sleeve.asset_class
            session = decision_session(ac, now)
            if session is None or runner.last_session(sym) == session:
                continue
            self.history.refresh(sym, ac)
            if ac is AssetClass.CRYPTO:
                if (self.history.last_date(sym) or "") < session:
                    self._problem(f"stale-{sym}", f"{sym}: daily candle for {session} not available yet")
                    continue
                closes = self.history.closes_through(sym, session)
                px, why = self.guard.check(f"{sym}:close", closes[-1], now)
            else:
                need = previous_trading_day(date.fromisoformat(session)).isoformat()
                if (self.history.last_date(sym) or "") < need:
                    self._problem(f"stale-{sym}", f"{sym}: history ends {self.history.last_date(sym)}, need {need}")
                    continue
                px = self._quote(sym, ac, now)
                why = "no usable quote"
                closes = self.history.closes_through(sym, need) + ([px] if px is not None else [])
            if px is None:
                self._problem(f"price-{sym}", f"{sym}: decision held back: {why}")
                continue
            acts = runner.decide(sym, closes, px, now, session=session)
            out += [f"{sym} {session}: {a}" for a in acts] or [f"{sym} {session}: no change"]
        return out

    # --- the loop -----------------------------------------------------------
    def step(self, now: datetime | None = None) -> list[str]:
        now = now or datetime.now(timezone.utc)
        out: list[str] = []
        try:
            out += self.apply_commands(now)
        except Exception as e:
            self._problem("commands", f"dashboard command failed: {e!r}")
        try:
            out += self.drain_alerts(now)
        except Exception as e:  # never let one bad alert stop the loop
            self._problem("alerts", f"alert handling failed: {e!r}")
        if self.copier is not None:
            try:
                out += self.copier.step(now, paused=self.paused())
            except Exception as e:  # Hyperliquid or price trouble never stops the loop
                self._problem("copy", f"copy trading failed: {e!r}")
        if self.desk is not None:
            try:
                out += self.desk.step(now)
            except Exception as e:  # manual mode trouble never stops the loop
                self._problem("manual", f"manual mode failed: {e!r}")
        if self.broker_sync is not None and self.broker_sync.due():
            try:
                for msg in self.broker_sync.run(now):
                    self._problem(f"broker-{msg[:40]}", msg)
            except Exception as e:
                self._problem("broker-sync", f"Alpaca sync failed: {e!r}")
        for r in self.runners:
            for part in (self.watch_stops, self.decide_due):
                try:
                    out += part(r, now)
                except Exception as e:
                    self._problem(f"{r.gw.account}-{part.__name__}", f"{r.gw.account} {part.__name__} failed: {e!r}")
                    self.log(traceback.format_exc())
        self.last_step = now
        self._snapshot = self.status()
        try:
            self._build_dashboard(now)
        except Exception as e:
            self._problem("dashboard", f"dashboard data failed: {e!r}")
        if self.heartbeat_path:
            tmp = self.heartbeat_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(self._snapshot, default=str), encoding="utf-8")
            os.replace(tmp, self.heartbeat_path)   # atomic: a reader never sees half a file
        for line in out:
            self.log(f"{now:%Y-%m-%d %H:%M:%S}Z {line}")
        return out

    def run_forever(self, interval: float = 30.0, stop: Callable[[], bool] = lambda: False) -> None:
        self.notifier.send("tradebot daemon started (paper)", key="start")
        while not stop():
            self.step()
            time.sleep(interval)
