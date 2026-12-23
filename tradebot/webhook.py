"""TradingView alert webhook + health check.

An alert becomes a normal trade idea: it goes through the same RiskManager as the scanner,
so it needs a stop and a 2R target and must pass every rulebook limit. The webhook never
places an order itself. It only queues the idea for the daemon's main loop, which owns the
journal (sqlite connections stay on one thread).

TradingView alert message (JSON), for example:
    {"secret": "<WEBHOOK_SECRET>", "id": "{{timenow}}-{{ticker}}", "symbol": "BTC-USD",
     "setup": "TV: breakout", "entry": 64000, "stop": 63000, "target": 66500}
Optional: "time_stop_hours": 4, "exit_by_et": "11:30".
Duplicates with the same "id" are ignored (TradingView can retry).

Protections: secret check (constant time), 10 KB body limit, per-minute rate limit,
duplicate-id suppression, numeric sanity checks.

TradingView only posts to public HTTPS URLs on ports 80/443, so on a laptop you need a
tunnel (for example Cloudflare Tunnel) pointing at this server.
"""
from __future__ import annotations

import hmac
import json
import math
import queue
import re
import threading
import time
from collections import OrderedDict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

from .config import CRYPTO_UNIVERSE
from .models import AssetClass, Signal

MAX_BODY = 10_000
_SYMBOL = re.compile(r"^[A-Z0-9.\-]{1,15}$")
_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _num(payload: dict, key: str, required: bool = True) -> float | None:
    v = payload.get(key)
    if v in (None, ""):
        if required:
            raise ValueError(f"{key} is required")
        return None
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be a number") from None
    if not math.isfinite(x) or x <= 0:
        raise ValueError(f"{key} must be a positive number")
    return x


class Ignored(Exception):
    """A valid, signed alert the bot deliberately does nothing with (answered 200)."""


_QUOTES = ("USDT", "USDC", "USD")


def normalize_symbol(raw: str, crypto_universe=CRYPTO_UNIVERSE) -> tuple[str, AssetClass]:
    """TradingView tickers -> the bot's symbols: COINBASE:BTCUSD / BINANCE:BTCUSDT / BTCUSD / BTC-USD
    -> BTC-USD (crypto); NASDAQ:AAPL / AAPL -> AAPL (stock)."""
    exch, _, sym = raw.upper().strip().rpartition(":")
    sym = sym.replace("/", "-")
    known = {s.upper() for s in crypto_universe}
    if sym in known or sym.endswith(("-USD", "-USDC", "-USDT")):
        base, quote = sym.rsplit("-", 1)
        return f"{base}-USD" if quote == "USDT" else sym, AssetClass.CRYPTO
    cryptoish = exch in {"COINBASE", "BINANCE", "BYBIT", "KRAKEN", "BITSTAMP", "CRYPTO", "OKX", "GEMINI"}
    for q in _QUOTES:
        if cryptoish and sym.endswith(q) and len(sym) > len(q):
            return f"{sym[:-len(q)]}-USD" if q == "USDT" else f"{sym[:-len(q)]}-{q}", AssetClass.CRYPTO
    return sym, AssetClass.STOCK


def parse_alert(payload: dict, secret: str, crypto_universe=CRYPTO_UNIVERSE) -> tuple[Signal, str | None]:
    """Validate an incoming alert. Returns (signal, alert id). Raises PermissionError / ValueError /
    Ignored. A Pine Script strategy can send its fields in "order" (the alert message
    {"secret": "...", "order": {{strategy.order.alert_message}}}) so the secret never sits in the script."""
    if not secret:
        raise ValueError("webhook secret is not configured")
    if not hmac.compare_digest(str(payload.get("secret", "")).encode(), secret.encode()):
        raise PermissionError("bad secret")
    if isinstance(payload.get("order"), dict):
        payload = {**payload["order"], "secret": payload["secret"]}
    side = str(payload.get("side", "buy")).lower()
    if side in ("sell", "exit", "close"):
        raise Ignored("sell/exit alert ignored: the bot manages its own exits (stop, target, time stop)")
    if side != "buy":
        raise ValueError("long-only: side must be buy")
    symbol, asset = normalize_symbol(str(payload.get("symbol", "")), crypto_universe)
    if not _SYMBOL.match(symbol):
        raise ValueError("bad symbol")
    entry, stop, target = _num(payload, "entry"), _num(payload, "stop"), _num(payload, "target")
    tsh = _num(payload, "time_stop_hours", required=False)
    exit_by = payload.get("exit_by_et")
    if exit_by is not None and not _HHMM.match(str(exit_by)):
        raise ValueError("exit_by_et must be HH:MM")
    setup = str(payload.get("setup") or "TV: alert")[:40]
    if not setup.startswith("TV:"):
        setup = "TV: " + setup
    alert_id = payload.get("id")
    alert_id = str(alert_id)[:100] if alert_id not in (None, "") else None
    sig = Signal(symbol, asset, setup, entry=entry, stop=stop, target2=target, time_stop_hours=tsh,
                 exit_by_et=str(exit_by) if exit_by else None, reason=f"TradingView alert {alert_id or ''}".strip())
    return sig, alert_id


class Gate:
    """Rate limit + duplicate suppression, shared by all request threads."""

    def __init__(self, max_per_minute: int = 30, remember: int = 1000):
        self.max_per_minute = max_per_minute
        self._times: deque = deque()
        self._seen: OrderedDict = OrderedDict()
        self._remember = remember
        self._lock = threading.Lock()

    def allow(self, alert_id: str | None, now: float | None = None) -> tuple[bool, str]:
        now = time.monotonic() if now is None else now
        with self._lock:
            while self._times and now - self._times[0] > 60:
                self._times.popleft()
            if len(self._times) >= self.max_per_minute:
                return False, "rate limit"
            if alert_id is not None:
                if alert_id in self._seen:
                    return False, "duplicate"
                self._seen[alert_id] = True
                if len(self._seen) > self._remember:
                    self._seen.popitem(last=False)
            self._times.append(now)
            return True, ""


class WebhookServer:
    """POST /webhook queues Signals; GET /health returns status_fn() as JSON.

    Optional dashboard: GET / serves the page, GET /api/state returns state_fn(), GET /api/live
    returns live_fn() (read-only intraday prices), and
    POST /api/kill (same secret) queues ("kill", reason) on `commands`. Handlers never touch
    the journal: the daemon's main loop builds the state and applies commands.
    """

    def __init__(self, host: str, port: int, secret: str, signals: queue.Queue,
                 status_fn: Callable[[], dict], log_fn: Callable[[str], None] = print,
                 max_per_minute: int = 30, state_fn: Callable[[], dict] | None = None,
                 page_fn: Callable[[], str] | None = None, commands: queue.Queue | None = None,
                 live_fn: Callable[[], dict] | None = None, spy_fn: Callable[[], dict] | None = None):
        gate = Gate(max_per_minute)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):  # quiet; the daemon logs to the journal
                pass

            def _send(self, code: int, body, ctype: str = "application/json"):
                data = body.encode() if isinstance(body, str) else json.dumps(body, default=str).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/health":
                    return self._send(200, status_fn())
                if self.path in ("/", "/dashboard") and page_fn is not None:
                    return self._send(200, page_fn(), "text/html; charset=utf-8")
                if self.path == "/api/state" and state_fn is not None:
                    return self._send(200, state_fn())
                if self.path == "/api/spyday" and spy_fn is not None:   # read-only SPY chart + indicator lines
                    try:
                        return self._send(200, spy_fn())
                    except Exception as e:
                        return self._send(503, {"error": f"SPY chart unavailable: {e}"[:200]})
                if self.path == "/api/live" and live_fn is not None:   # read-only prices
                    try:
                        return self._send(200, live_fn())
                    except Exception as e:
                        return self._send(503, {"error": f"live prices unavailable: {e}"[:200]})
                self._send(404, {"error": "not found"})

            def _kill(self):
                try:
                    length = int(self.headers.get("Content-Length", 0))
                    if length <= 0 or length > MAX_BODY:
                        raise ValueError("bad body size")
                    payload = json.loads(self.rfile.read(length))
                    if not isinstance(payload, dict):
                        raise ValueError("body must be a JSON object")
                except (ValueError, json.JSONDecodeError) as e:
                    return self._send(400, {"error": str(e)})
                if not secret or not hmac.compare_digest(str(payload.get("secret", "")).encode(), secret.encode()):
                    log_fn("dashboard kill rejected: bad secret")
                    return self._send(401, {"error": "unauthorized"})
                action = "kill" if self.path == "/api/kill" else str(payload.get("action", ""))
                if action not in ("kill", "pause", "resume", "sync", "take", "close", "log"):
                    return self._send(400, {"error": "action must be kill, pause, resume, sync, take, close or log"})
                if action == "log":   # a real-money trade typed into the dashboard: diary only, no order
                    try:
                        reason = clean_real_trade(payload.get("arg"))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                elif action in ("take", "close"):   # manual mode: the alert id or trade number
                    reason = str(payload.get("arg") or "")[:40]
                    if not re.fullmatch(r"[A-Za-z0-9-]+", reason):
                        return self._send(400, {"error": "take/close need an alert id or trade number"})
                else:
                    reason = str(payload.get("reason") or f"dashboard {action}")[:100]
                commands.put((action, reason))
                self._send(202, {"status": f"{action} queued"})

            def do_POST(self):
                if self.path in ("/api/kill", "/api/command") and commands is not None:
                    return self._kill()
                if self.path != "/webhook":
                    return self._send(404, {"error": "not found"})
                try:
                    length = int(self.headers.get("Content-Length", 0))
                    if length <= 0 or length > MAX_BODY:
                        raise ValueError("bad body size")
                    payload = json.loads(self.rfile.read(length))
                    if not isinstance(payload, dict):
                        raise ValueError("body must be a JSON object")
                    sig, alert_id = parse_alert(payload, secret)
                except Ignored as e:
                    log_fn(f"webhook: {e}")
                    return self._send(200, {"status": str(e)})
                except PermissionError:
                    log_fn("webhook rejected: bad secret")
                    return self._send(401, {"error": "unauthorized"})
                except (ValueError, json.JSONDecodeError) as e:
                    log_fn(f"webhook rejected: {e}")
                    return self._send(400, {"error": str(e)})
                ok, why = gate.allow(alert_id)
                if not ok:
                    log_fn(f"webhook ignored ({why}): {sig.symbol} id={alert_id}")
                    return self._send(429 if why == "rate limit" else 200, {"status": why})
                signals.put(sig)
                self._send(202, {"status": "queued for risk check"})

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()


def clean_real_trade(raw) -> dict:
    """Check a real-trade diary entry from the dashboard; raises ValueError with a plain reason."""
    from .journal import MISTAKE_TAGS
    if not isinstance(raw, dict):
        raise ValueError("trade details missing")
    sym = str(raw.get("symbol", "")).strip().upper()
    if not re.fullmatch(r"[A-Z][A-Z.]{0,9}", sym):
        raise ValueError("symbol looks wrong")
    side = str(raw.get("side", "")).upper()
    if side not in ("BUY", "SELL"):
        raise ValueError("side must be long or short")
    out = {"symbol": sym, "side": side}
    for k, hi in (("entry", 1e6), ("stop", 1e6), ("exit", 1e6), ("qty", 1e6), ("fees", 1e4)):
        v = raw.get(k, 0 if k == "fees" else None)
        try:
            v = float(v)
        except (TypeError, ValueError):
            raise ValueError(f"{k} must be a number") from None
        if not math.isfinite(v) or v < 0 or v > hi or (k != "fees" and v == 0):
            raise ValueError(f"{k} is out of range")
        out[k] = v
    d = 1 if side == "BUY" else -1
    if (out["entry"] - out["stop"]) * d <= 0:
        raise ValueError("stop must be below entry for a long, above entry for a short")
    out["setup"] = re.sub(r"[^\w :()/+.-]", "", str(raw.get("setup") or "other"))[:40] or "other"
    m = str(raw.get("mistake") or "none")
    if m not in MISTAKE_TAGS:
        raise ValueError("unknown mistake tag")
    out["mistake"] = m
    out["followed"] = bool(raw.get("followed", True))
    out["note"] = re.sub(r"[\x00-\x1f]", " ", str(raw.get("note") or ""))[:200]
    return out
