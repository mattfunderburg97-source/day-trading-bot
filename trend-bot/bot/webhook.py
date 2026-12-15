"""HTTP server: TradingView alert webhook + health check + live dashboard.

TradingView alert message (JSON) example:
    {"secret": "<your secret>", "symbol": "BTC-USD", "action": "buy", "qty": 0.01}
action: buy | sell | close     qty: optional (defaults to the instrument's configured size)
optional: "order_type": "limit", "price": 64000
optional: "id": "{{timenow}}-{{ticker}}"   -> duplicates with the same id are ignored (TradingView can retry)

Protections: secret check (constant-time), 10 KB body limit, per-minute rate limit,
duplicate-id suppression, symbol whitelist.

TradingView only posts to public HTTPS URLs on ports 80/443, so on a laptop you need a
tunnel (e.g. Cloudflare Tunnel or ngrok) pointing at this server.
"""
from __future__ import annotations

import hmac
import json
import queue
import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Callable

MAX_BODY = 10_000


@dataclass
class Signal:
    symbol: str
    action: str           # buy | sell | close
    qty: float | None = None
    order_type: str = "market"
    price: float | None = None
    source: str = "tradingview"
    id: str | None = None


def parse_signal(payload: dict, secret: str, known_symbols: set[str]) -> Signal:
    """Validate an incoming alert. Raises ValueError with a safe message on any problem."""
    if not secret:
        raise ValueError("webhook secret is not configured")
    if not hmac.compare_digest(str(payload.get("secret", "")), secret):
        raise PermissionError("bad secret")
    symbol = str(payload.get("symbol", "")).upper().strip()
    if symbol not in known_symbols:
        raise ValueError(f"unknown symbol {symbol!r}")
    action = str(payload.get("action", "")).lower().strip()
    if action not in ("buy", "sell", "close"):
        raise ValueError("action must be buy, sell or close")
    qty = payload.get("qty")
    if qty is not None:
        qty = float(qty)
        if qty <= 0:
            raise ValueError("qty must be positive")
    order_type = str(payload.get("order_type", "market")).lower()
    if order_type not in ("market", "limit"):
        raise ValueError("order_type must be market or limit")
    price = payload.get("price")
    price = float(price) if price is not None else None
    if order_type == "limit" and not (price and price > 0):
        raise ValueError("limit orders need a positive price")
    sig_id = payload.get("id")
    sig_id = str(sig_id)[:100] if sig_id not in (None, "") else None
    return Signal(symbol, action, qty, order_type, price, id=sig_id)


class Gate:
    """Rate limit + duplicate suppression, shared by all request threads."""

    def __init__(self, max_per_minute: int = 30, remember: int = 1000):
        self.max_per_minute = max_per_minute
        self._times: deque = deque()
        self._seen: OrderedDict = OrderedDict()
        self._remember = remember
        self._lock = threading.Lock()

    def allow(self, sig_id: str | None, now: float | None = None) -> tuple[bool, str]:
        now = time.monotonic() if now is None else now
        with self._lock:
            while self._times and now - self._times[0] > 60:
                self._times.popleft()
            if len(self._times) >= self.max_per_minute:
                return False, "rate limit"
            if sig_id is not None:
                if sig_id in self._seen:
                    return False, "duplicate"
                self._seen[sig_id] = True
                if len(self._seen) > self._remember:
                    self._seen.popitem(last=False)
            self._times.append(now)
            return True, ""


class BotServer:
    def __init__(self, host: str, port: int, secret: str, known_symbols: set[str],
                 signals: queue.Queue, status_fn: Callable[[], dict],
                 dashboard_fn: Callable[[], str], log_fn: Callable[[str, str], None],
                 max_per_minute: int = 30):
        gate = Gate(max_per_minute)

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):   # keep stdout quiet; we log to the journal
                pass

            def _send(self, code: int, body: str, ctype: str = "application/json"):
                data = body.encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.path == "/health":
                    self._send(200, json.dumps(status_fn(), default=str))
                elif self.path in ("/", "/dashboard"):
                    self._send(200, dashboard_fn(), "text/html; charset=utf-8")
                else:
                    self._send(404, '{"error":"not found"}')

            def do_POST(self):
                if self.path != "/webhook":
                    return self._send(404, '{"error":"not found"}')
                try:
                    length = int(self.headers.get("Content-Length", 0))
                    if length <= 0 or length > MAX_BODY:
                        raise ValueError("bad body size")
                    payload = json.loads(self.rfile.read(length))
                    if not isinstance(payload, dict):
                        raise ValueError("body must be a JSON object")
                    sig = parse_signal(payload, secret, known_symbols)
                except PermissionError:
                    log_fn("webhook rejected: bad secret", "WARN")
                    return self._send(401, '{"error":"unauthorized"}')
                except (ValueError, json.JSONDecodeError) as e:
                    log_fn(f"webhook rejected: {e}", "WARN")
                    return self._send(400, json.dumps({"error": str(e)}))
                ok, why = gate.allow(sig.id)
                if not ok:
                    log_fn(f"webhook ignored ({why}): {sig.action} {sig.symbol} id={sig.id}", "WARN")
                    code = 429 if why == "rate limit" else 200
                    return self._send(code, json.dumps({"status": why}))
                signals.put(sig)
                log_fn(f"webhook signal queued: {sig.action} {sig.symbol} qty={sig.qty}", "INFO")
                self._send(202, '{"status":"queued"}')

        self.httpd = ThreadingHTTPServer((host, port), Handler)
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self):
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
