"""Mirror the dashboard to the online copy on Netlify (CLOUD_URL) and carry its button presses back.

Runs as its own process (`tradebot cloud-sync`, started by run_forever when CLOUD_URL is set). It only
talks to the local dashboard (127.0.0.1:8787) and to CLOUD_URL; nothing on the internet can reach the PC.

- Every 20 s in US market hours (2 min otherwise) it sends /api/state; prices, the SPY chart, the page
  itself and the login check are sent less often. The push carries CLOUD_PUSH_TOKEN; the site only
  stores its SHA-256.
- Login: the site gets PBKDF2-SHA256(CLOUD_VIEW_PASSWORD), never the password.
- Buttons: the browser signs {action, arg, reason, ts, nonce} with HMAC-SHA256(WEBHOOK_SECRET). Here the
  signature, age (10 min) and nonce are checked before the command goes to the local /api/command
  with the real secret, which re-checks everything as for a click on the PC. The result code goes
  back on the next push so the page can say "done" or "wrong secret".
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.error
import urllib.request
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
MAX_AGE_MS = 10 * 60 * 1000
PBKDF2_ITER = 200_000

# seconds between sends of each item: (market hours, otherwise)
EVERY = {"state": (20, 120), "live": (60, 600), "spyday": (120, 900), "page": (600, 1800), "auth": (600, 1800)}
LOCAL_PATHS = {"state": "/api/state", "live": "/api/live", "spyday": "/api/spyday", "page": "/"}


def market_hours(now: datetime) -> bool:
    """Weekdays 9:00-16:30 ET: when alerts and Take buttons matter, so sync faster."""
    et = now.astimezone(ET)
    return et.weekday() < 5 and (9, 0) <= (et.hour, et.minute) < (16, 30)


def auth_record(password: str, salt: bytes | None = None, iterations: int = PBKDF2_ITER) -> dict:
    salt = salt or secrets.token_bytes(16)
    h = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations, 32)
    return {"salt": salt.hex(), "iter": iterations, "hash": h.hex()}


def verify_command(cmd: dict, secret: str, now_ms: int, seen: dict[str, int]) -> tuple[int, dict | None]:
    """(status, payload). 202 = good to run; 401 bad signature; 408 too old; 409 already run; 400 malformed."""
    payload, sig, nonce = cmd.get("payload"), str(cmd.get("sig", "")), str(cmd.get("nonce", ""))
    if not isinstance(payload, str) or not secret:
        return 400, None
    want = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, sig):
        return 401, None
    try:
        body = json.loads(payload)
    except json.JSONDecodeError:
        return 400, None
    if not isinstance(body, dict) or body.get("nonce") != nonce:
        return 400, None
    if abs(now_ms - int(body.get("ts") or 0)) > MAX_AGE_MS:
        return 408, None
    if nonce in seen:
        return 409, None
    seen[nonce] = now_ms
    for k, t in list(seen.items()):   # forget nonces once they could no longer pass the age check
        if now_ms - t > 2 * MAX_AGE_MS:
            del seen[k]
    return 202, body


def _http(method: str, url: str, body: dict | None = None, headers: dict | None = None,
          timeout: float = 30) -> tuple[int, bytes]:
    data = json.dumps(body, default=str).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", "User-Agent": "tradebot-cloud-sync",
                                          **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()


class CloudSync:
    def __init__(self, url: str, push_token: str, password: str, secret: str,
                 local: str = "http://127.0.0.1:8787", http=_http, clock=time.time, log=print):
        self.url, self.token, self.secret, self.local = url.rstrip("/"), push_token, secret, local.rstrip("/")
        # salt fixed by the keys: restarting the sync keeps logins; a new password (or token) ends them
        self.auth = auth_record(password, salt=hashlib.sha256(f"tradebot-login|{push_token}".encode()).digest()[:16])
        self.http, self.clock, self.log = http, clock, log
        self.last: dict[str, float] = {}
        self.seen: dict[str, int] = {}
        self.results: dict[str, int] = {}
        self.ok_once = False

    def due(self, now: float) -> list[str]:
        fast = market_hours(datetime.fromtimestamp(now, ET))
        return [k for k, (a, b) in EVERY.items() if now - self.last.get(k, -1e12) >= (a if fast else b)]

    def _local(self, item: str):
        code, raw = self.http("GET", self.local + LOCAL_PATHS[item], timeout=60)
        if code != 200:
            raise RuntimeError(f"local {LOCAL_PATHS[item]} answered {code}")
        return raw.decode() if item == "page" else json.loads(raw)

    def step(self) -> int:
        """One push: due items + results of earlier commands; then run any commands that came back."""
        now = self.clock()
        body: dict = {}
        for item in self.due(now):
            try:
                body[item] = self.auth if item == "auth" else self._local(item)
            except Exception as e:   # the daemon may be restarting; try again next round
                self.log(f"cloud-sync: {item} unavailable ({str(e)[:120]})")
        if self.results:
            body["results"] = dict(self.results)
        code, raw = self.http("POST", self.url + "/api/push", body, {"X-Push-Token": self.token})
        if code != 200:
            self.log(f"cloud-sync: push answered HTTP {code}: {raw[:200]!r}")
            return 0
        for item in body:
            if item != "results":
                self.last[item] = now
        self.results.clear()
        if not self.ok_once:
            self.ok_once = True
            self.log(f"cloud-sync: connected to {self.url}")
        try:
            commands = json.loads(raw).get("commands") or []
        except json.JSONDecodeError:
            commands = []
        for cmd in commands:
            self.results[str(cmd.get("nonce"))] = self.run_command(cmd, int(now * 1000))
        if self.results:   # report right away so the page isn't left waiting
            return self.step()
        return len(commands)

    def run_command(self, cmd: dict, now_ms: int) -> int:
        status, body = verify_command(cmd, self.secret, now_ms, self.seen)
        if status != 202:
            self.log(f"cloud-sync: online command refused ({ {400: 'malformed', 401: 'wrong secret', 408: 'too old', 409: 'already run'}[status] })")
            return status
        code, raw = self.http("POST", self.local + "/api/command",
                              {"secret": self.secret, "action": body.get("action"), "arg": body.get("arg"),
                               "reason": str(body.get("reason") or "online dashboard")[:100]})
        self.log(f"cloud-sync: online {body.get('action')} -> HTTP {code}")
        return code

    def run_forever(self, tick: float = 5.0) -> None:
        self.log(f"cloud-sync: mirroring the dashboard to {self.url} (every 20 s in market hours, 2 min otherwise)")
        while True:
            try:
                self.step()
            except Exception as e:   # network blips: keep going
                self.log(f"cloud-sync: {str(e)[:200]}")
            time.sleep(tick)


def setup(env_path: Path, url: str, hash_file: Path) -> list[str]:
    """Add CLOUD_URL / CLOUD_PUSH_TOKEN / CLOUD_VIEW_PASSWORD to .env (keeping any already there) and
    write the token's SHA-256 for the Netlify site. Returns the names it added; never prints values."""
    text = env_path.read_text(encoding="utf-8") if env_path.exists() else ""
    have = {ln.split("=", 1)[0].strip(): ln.split("=", 1)[1].strip()
            for ln in text.splitlines() if "=" in ln and not ln.lstrip().startswith("#")}
    alphabet = "abcdefghjkmnpqrstuvwxyz23456789"
    new = {"CLOUD_URL": url.rstrip("/"), "CLOUD_PUSH_TOKEN": secrets.token_urlsafe(32),
           "CLOUD_VIEW_PASSWORD": "-".join("".join(secrets.choice(alphabet) for _ in range(4)) for _ in range(4))}
    added = [k for k in new if not have.get(k)]
    if added:
        lines = text.rstrip("\n").split("\n") if text else []
        lines = [ln for ln in lines if ln.split("=", 1)[0].strip() not in added]
        lines += ["", "# online dashboard (Netlify): see cloud/README.md"] + [f"{k}={new[k]}" for k in added]
        env_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        have.update({k: new[k] for k in added})
    digest = hashlib.sha256(have["CLOUD_PUSH_TOKEN"].encode()).hexdigest()
    hash_file.write_text("// SHA-256 of CLOUD_PUSH_TOKEN (written by `tradebot cloud-setup`; not secret)\n"
                         f'export const PUSH_HASH = "{digest}";\n', encoding="utf-8")
    return added


def from_env() -> CloudSync:
    need = ["CLOUD_URL", "CLOUD_PUSH_TOKEN", "CLOUD_VIEW_PASSWORD", "WEBHOOK_SECRET"]
    missing = [k for k in need if not os.environ.get(k, "").strip()]
    if missing:
        raise SystemExit(f"cloud-sync needs {', '.join(missing)} in .env (run `tradebot cloud-setup`)")
    port = os.environ.get("DASHBOARD_PORT", "8787").strip() or "8787"
    return CloudSync(os.environ["CLOUD_URL"].strip(), os.environ["CLOUD_PUSH_TOKEN"].strip(),
                     os.environ["CLOUD_VIEW_PASSWORD"].strip(), os.environ["WEBHOOK_SECRET"].strip(),
                     local=f"http://127.0.0.1:{port}")
