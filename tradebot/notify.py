"""Phone/desktop alerts. Never blocks the trading loop and never crashes it.

Set NOTIFY_URL in .env to one of:
  https://ntfy.sh/<your-random-topic>      free push notifications (install the ntfy app, subscribe to the topic)
  https://discord.com/api/webhooks/...     a Discord channel webhook
Leave it empty to disable.
"""
from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request


class Notifier:
    def __init__(self, url: str = "", min_repeat_seconds: float = 900, sender=None):
        self.url = url.strip()
        self.min_repeat = min_repeat_seconds
        self._last: dict[str, float] = {}
        self._send = sender or self._http_send
        self.sent: list[str] = []          # kept for tests / the dashboard

    @property
    def enabled(self) -> bool:
        return bool(self.url)

    def _http_send(self, text: str) -> None:
        if "discord.com/api/webhooks" in self.url:
            body, ctype = json.dumps({"content": text[:1900]}).encode(), "application/json"
        else:
            body, ctype = text.encode()[:4000], "text/plain; charset=utf-8"
        # Discord (Cloudflare) rejects urllib's default User-Agent with 403, so send our own.
        headers = {"Content-Type": ctype, "Title": "Trading bot",
                   "User-Agent": "tradebot-notifier/0.1 (+https://github.com)"}
        req = urllib.request.Request(self.url, data=body, headers=headers)
        urllib.request.urlopen(req, timeout=10).read()

    def send(self, text: str, key: str | None = None, wait: bool = False) -> bool:
        """Send unless the same key was sent within min_repeat_seconds. Returns True if queued."""
        if not self.enabled:
            return False
        k = key or text
        now = time.monotonic()
        if now - self._last.get(k, -1e18) < self.min_repeat:
            return False
        self._last[k] = now
        self.sent.append(text)

        def _go():
            try:
                self._send(text)
            except Exception as e:   # an alert failing must never affect trading, but say so in the log
                why = f"HTTP {e.code}" if isinstance(e, urllib.error.HTTPError) else type(e).__name__
                first = (text.splitlines() or [""])[0][:80]   # never the URL: it is a secret
                print(f"alert NOT delivered ({why}): {first}", flush=True)

        t = threading.Thread(target=_go, daemon=True)
        t.start()
        if wait:
            t.join(timeout=15)
        return True
