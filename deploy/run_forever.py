"""Keeps the bot running 24/7: restarts it if it crashes, with backoff.

    python deploy/run_forever.py

The daemon's output (and any crash traceback) goes to daemon.log; restarts go to
supervisor.log. On Windows the daemon is tied to this supervisor with a job object,
so stopping the supervisor (e.g. Stop-ScheduledTask) stops the daemon too.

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
DAEMON_LOG_MAX = 10 * 1024 * 1024  # rotate to daemon.log.1 past 10 MB


def log(msg: str) -> None:
    LOG.parent.mkdir(exist_ok=True)
    line = f"{datetime.now().isoformat(timespec='seconds')} {msg}"
    print(line, flush=True)  # a no-op under pythonw
    with LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")


def _rotate_daemon_log() -> None:
    try:
        if DAEMON_LOG.stat().st_size > DAEMON_LOG_MAX:
            DAEMON_LOG.replace(DAEMON_LOG.with_name(DAEMON_LOG.name + ".1"))
    except FileNotFoundError:
        pass


def _kill_with_supervisor(proc: subprocess.Popen):
    """Windows: put `proc` in a kill-on-close job object.

    The job handle lives as long as this supervisor; when the supervisor ends for any
    reason (Stop-ScheduledTask, crash, Task Manager), Windows closes the handle and
    kills the daemon. Without this the daemon is orphaned and keeps port 8787.
    Returns the handle (keep a reference) or None where unsupported.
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
        log(f"warning: CreateJobObject failed ({ctypes.get_last_error()}); daemon may outlive supervisor")
        return None
    info = EXTENDED()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info))  # 9 = ExtendedLimitInformation
    ok = ok and k32.AssignProcessToJobObject(job, wintypes.HANDLE(int(proc._handle)))
    if not ok:
        log(f"warning: job object setup failed ({ctypes.get_last_error()}); daemon may outlive supervisor")
    return job


def run_daemon_once() -> int:
    _rotate_daemon_log()
    with DAEMON_LOG.open("ab") as out:
        out.write(f"--- {datetime.now().isoformat(timespec='seconds')} daemon start ---\n".encode())
        out.flush()
        proc = subprocess.Popen([sys.executable, "-u", "-m", "tradebot", "daemon"], cwd=ROOT,
                                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        job = _kill_with_supervisor(proc)  # noqa: F841 (must stay referenced while the daemon runs)
        try:
            return proc.wait()
        except KeyboardInterrupt:
            proc.terminate()
            proc.wait(timeout=30)
            raise


def main() -> None:
    backoff = 5
    while True:
        started = time.time()
        log("starting tradebot daemon")
        code = run_daemon_once()
        if code == 0:
            log("bot exited cleanly; not restarting")
            return
        ran = time.time() - started
        backoff = 5 if ran > 300 else min(backoff * 2, 300)   # reset if it ran a while
        log(f"bot exited with code {code} after {ran:.0f}s; restarting in {backoff}s (see daemon.log)")
        time.sleep(backoff)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        log("supervisor stopped by user")
