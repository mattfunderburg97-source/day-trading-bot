"""Cloudflare quick tunnel for TradingView alerts (`tradebot tunnel`).

Runs `cloudflared tunnel --url http://127.0.0.1:<WEBHOOK_PUBLIC_PORT>`: a free, account-less
https://<random>.trycloudflare.com address that forwards to the daemon's webhook-only listener
(POST /webhook and nothing else; every alert still needs WEBHOOK_SECRET). The address changes
whenever the tunnel restarts, so each new one is written to TUNNEL_URL_FILE and sent to Discord.
The supervisor runs this when TRADEBOT_TUNNEL=quick and restarts it if it stops.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable, Iterable

URL_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")
DEFAULT_PATHS = (r"C:\Program Files (x86)\cloudflared\cloudflared.exe", r"C:\Program Files\cloudflared\cloudflared.exe")


def find_cloudflared() -> str | None:
    env = os.environ.get("CLOUDFLARED", "").strip()
    if env and Path(env).exists():
        return env
    return shutil.which("cloudflared") or next((p for p in DEFAULT_PATHS if Path(p).exists()), None)


def url_file() -> Path:
    raw = os.environ.get("TUNNEL_URL_FILE", "").strip()
    if raw:
        return Path(raw)
    journal = os.environ.get("TRADEBOT_JOURNAL", "journal.db")
    return Path(journal).resolve().parent / "tunnel_url.txt"


def watch(lines: Iterable[str], on_url: Callable[[str], None], echo: Callable[[str], None] = print) -> str | None:
    """Pass cloudflared's log through; call on_url once per new public address."""
    last = None
    for line in lines:
        echo(line.rstrip())
        m = URL_RE.search(line)
        if m and m.group(0) != last:
            last = m.group(0)
            on_url(last)
    return last


def announce(url: str, notify: Callable[[str], None] | None, path: Path) -> None:
    hook = url + "/webhook"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(hook + "\n", encoding="utf-8")
    print(f"TradingView webhook URL: {hook}  (saved to {path})", flush=True)
    if notify:
        notify(f"TradingView webhook address is now {hook} - paste it into your TradingView alerts "
               f"(it changes whenever the PC or tunnel restarts)")


def run(port: int, notify: Callable[[str], None] | None = None) -> int:
    exe = find_cloudflared()
    if not exe:
        print("cloudflared not found: install it (winget install Cloudflare.cloudflared) or set CLOUDFLARED", flush=True)
        return 2
    cmd = [exe, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"]
    print("starting: " + " ".join(cmd), flush=True)
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", bufsize=1)
    path = url_file()
    try:
        watch(proc.stdout, lambda u: announce(u, notify, path), echo=lambda s: print(s, flush=True))
    finally:
        if proc.poll() is None:
            proc.terminate()
    return proc.wait()
