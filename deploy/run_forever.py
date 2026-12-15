"""Keeps the bot running 24/7: restarts it if it crashes, with backoff.

    python deploy/run_forever.py

Pair this with your OS so it also starts after a reboot:
  Windows: Task Scheduler -> "At startup" -> run this script (see README)
  macOS:   launchd plist / Linux: systemd unit (deploy/tradebot.service)
"""
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "supervisor.log"


def log(msg: str) -> None:
    LOG.parent.mkdir(exist_ok=True)
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)
    with LOG.open("a") as fh:
        fh.write(line + "\n")


def main() -> None:
    backoff = 5
    while True:
        started = time.time()
        log("starting tradebot daemon")
        code = subprocess.call([sys.executable, "-m", "tradebot", "daemon"], cwd=ROOT)
        if code == 0:
            log("bot exited cleanly; not restarting")
            return
        ran = time.time() - started
        backoff = 5 if ran > 300 else min(backoff * 2, 300)   # reset if it ran a while
        log(f"bot exited with code {code} after {ran:.0f}s; restarting in {backoff}s")
        time.sleep(backoff)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("supervisor stopped by user")
