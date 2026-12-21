"""Keeps the bot running 24/7: restarts each process if it crashes, with backoff.

    python deploy/run_forever.py

Runs the daemon (dashboard, webhook, trend sleeves) plus any paper autopilots listed in
TRADEBOT_AUTOPILOTS in .env, separated by "|", each one `tradebot run ... --auto`:

    TRADEBOT_AUTOPILOTS=crypto | stocks SPY QQQ AAPL NVDA TSLA

Each process logs to its own file (daemon.log, autopilot-crypto.log, autopilot-stocks.log)
and is restarted on its own; restarts go to supervisor.log. On Windows every child is tied
to this supervisor with a job object, so stopping the supervisor (e.g. Stop-ScheduledTask)
stops them all.

Pair this with your OS so it also starts after a reboot:
  Windows: Task Scheduler -> "At log on" (or "At startup") -> run this script with
           .venv\\Scripts\\pythonw.exe (no console window); see README
  macOS:   launchd plist / Linux: systemd unit (deploy/tradebot.service)
"""
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "supervisor.log"
DAEMON_LOG = ROOT / "daemon.log"
CHILD_LOG_MAX = 10 * 1024 * 1024  # rotate to <name>.log.1 past 10 MB
POLL_SECONDS = 2


def log(msg: str) -> None:
    LOG.parent.mkdir(exist_ok=True)
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)  # a no-op under pythonw
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _rotate(path: Path) -> None:
    try:
        if path.stat().st_size > CHILD_LOG_MAX:
            path.replace(path.with_name(path.name + ".1"))
    except FileNotFoundError:
        pass


def _make_kill_job():
    """Windows: a kill-on-close job object for the children.

    The job handle lives as long as this supervisor; when the supervisor ends for any
    reason (Stop-ScheduledTask, crash, Task Manager), Windows closes the handle and
    kills every child in it. Without this the daemon is orphaned and keeps port 8787.
    Returns (kernel32, handle), or None where unsupported.
    """
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class BASIC(ctypes.Structure):
        _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                    ("LimitFlags", wintypes.DWORD), ("MinimumWorkingSetSize", ctypes.c_size_t),
                    ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", wintypes.DWORD),
                    ("Affinity", ctypes.c_size_t), ("PriorityClass", wintypes.DWORD),
                    ("SchedulingClass", wintypes.DWORD)]

    class IO(ctypes.Structure):
        _fields_ = [(n, ctypes.c_ulonglong) for n in ("ReadOps", "WriteOps", "OtherOps",
                                                      "ReadBytes", "WriteBytes", "OtherBytes")]

    class EXTENDED(ctypes.Structure):
        _fields_ = [("BasicLimitInformation", BASIC), ("IoInfo", IO),
                    ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                    ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateJobObjectW.restype = wintypes.HANDLE
    k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, wintypes.LPCWSTR]
    k32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    k32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

    job = k32.CreateJobObjectW(None, None)
    if not job:
        log(f"warning: CreateJobObject failed ({ctypes.get_last_error()}); children may outlive supervisor")
        return None
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):  # 9 = Extended
        log(f"warning: job object setup failed ({ctypes.get_last_error()}); children may outlive supervisor")
    return k32, job


_JOB = None


def _tie_to_supervisor(proc: subprocess.Popen) -> None:
    if _JOB is None:
        return
    import ctypes
    from ctypes import wintypes
    k32, job = _JOB
    if not k32.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle))):
        log(f"warning: could not tie pid {proc.pid} to supervisor ({ctypes.get_last_error()})")


class Child:
    """One supervised process with its own log file and restart backoff."""

    def __init__(self, name: str, args: list[str], logfile: Path, stop_all_on_clean_exit: bool = False):
        self.name, self.args, self.logfile = name, args, logfile
        self.stop_all_on_clean_exit = stop_all_on_clean_exit
        self.proc: subprocess.Popen | None = None
        self.started = 0.0
        self.backoff = 5
        self.restart_at = 0.0   # 0 = start now

    def start(self) -> None:
        _rotate(self.logfile)
        with self.logfile.open("ab") as out:
            out.write(f"--- {datetime.now().isoformat(timespec='seconds')} {self.name} start ---\n".encode())
            out.flush()
            # Output goes to a file: without this, Windows writes it as cp1252 and the trade
            # cards' box-drawing characters crash the process (UnicodeEncodeError).
            env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
            self.proc = subprocess.Popen([sys.executable, "-u", "-m", "tradebot", *self.args], cwd=ROOT, env=env,
                                         stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        _tie_to_supervisor(self.proc)
        self.started = time.time()
        log(f"started {self.name} (pid {self.proc.pid}): tradebot {' '.join(self.args)}")

    def poll(self) -> str | None:
        """Start/restart as due. Returns 'stop' if the whole supervisor should stop."""
        now = time.time()
        if self.proc is None:
            if now >= self.restart_at:
                self.start()
            return None
        code = self.proc.poll()
        if code is None:
            return None
        self.proc = None
        ran = now - self.started
        if code == 0 and self.stop_all_on_clean_exit:
            log(f"{self.name} exited cleanly; stopping supervisor")
            return "stop"
        self.backoff = 5 if ran > 300 else min(self.backoff * 2, 300)   # reset if it ran a while
        self.restart_at = now + self.backoff
        log(f"{self.name} exited with code {code} after {ran:.0f}s; restarting in {self.backoff}s "
            f"(see {self.logfile.name})")
        return None

    def stop(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                self.proc.kill()


def autopilot_specs(raw: str) -> list[list[str]]:
    """'crypto | stocks SPY QQQ' -> [['crypto'], ['stocks', 'SPY', 'QQQ']]"""
    specs = []
    for part in raw.split("|"):
        words = part.split()
        if words and words[0] in ("crypto", "stocks"):
            specs.append(words)
        elif words:
            log(f"warning: ignoring autopilot {part.strip()!r} (must start with crypto or stocks)")
    return specs


def build_children() -> list[Child]:
    try:
        sys.path.insert(0, str(ROOT))
        from tradebot.config import load_dotenv
        load_dotenv(ROOT / ".env")
    except Exception as e:  # the daemon still loads .env itself
        log(f"warning: could not read .env ({e}); running the daemon only")
    # DASHBOARD_HOST=0.0.0.0 opens the dashboard to your home network (phone on the same Wi-Fi).
    host = os.environ.get("DASHBOARD_HOST", "").strip() or "127.0.0.1"
    children = [Child("daemon", ["daemon", "--host", host], DAEMON_LOG, stop_all_on_clean_exit=True)]
    # TRADEBOT_TUNNEL=quick: a Cloudflare quick tunnel to the daemon's webhook-only port, so
    # TradingView alerts can reach the bot (new address -> Discord + tunnel_url.txt).
    if os.environ.get("TRADEBOT_TUNNEL", "").strip().lower() == "quick":
        children.append(Child("tunnel", ["tunnel"], ROOT / "tunnel.log"))
    # TRADEBOT_SCOUT=5: the watch-only market scout rescans every 5 minutes (page at /scout,
    # TradingView watchlist file, alerts on newcomers). It never places orders.
    scout = os.environ.get("TRADEBOT_SCOUT", "").strip()
    if scout and scout != "0":
        children.append(Child("scout", ["scout", "--watch", scout], ROOT / "scout.log"))
    for spec in autopilot_specs(os.environ.get("TRADEBOT_AUTOPILOTS", "")):
        children.append(Child(f"autopilot-{spec[0]}", ["run", *spec, "--auto"],
                              ROOT / f"autopilot-{spec[0]}.log"))
    return children


def main() -> None:
    global _JOB
    _JOB = _make_kill_job()
    children = build_children()
    log("supervisor start: " + ", ".join(c.name for c in children))
    try:
        while True:
            for c in children:
                if c.poll() == "stop":
                    return
            time.sleep(POLL_SECONDS)
    finally:
        for c in children:
            c.stop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("supervisor stopped by user")
