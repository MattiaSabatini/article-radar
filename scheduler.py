"""Daily automatic Fetch new, run by the system even with the app closed: the Windows Task Scheduler on
Windows, cron on Linux (and macOS).

The settings page has a time box and Install / Remove buttons. Installing creates a task that
runs fetch_now.py every day at that time. If the PC was off at that time, the task runs as soon
as it is on again (on Linux: at the next start of the computer, see CRON_*). fetch_now.py writes
the day of its last run to a small state file.
"""
from __future__ import annotations

import errno
import getpass
import json
import re
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import date, datetime
from pathlib import Path

import db

TASK_NAME = "Article Radar daily fetch"
OLD_TASK_NAME = "arXiv Radar daily fetch"  # the app's name until November 2026
HERE = Path(__file__).parent
WINDOWS = sys.platform == "win32"
CRON_MARK = "# Article Radar daily fetch"  # ends our lines in the crontab, so we change only those


@contextmanager
def _file_lock(name: str, *, wait: bool = False):
    """Never unlink the file. All contenders must lock the same file."""
    path = db.DB_PATH.parent / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        handle.seek(0)
        fd = handle.fileno()
        try:
            if WINDOWS:
                import msvcrt
                # Byte zero can be locked even on an empty file.
                msvcrt.locking(fd, msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX if wait else fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            if wait or exc.errno not in (errno.EACCES, errno.EAGAIN):
                raise
            yield False
            return
        try:
            yield True
        finally:
            if WINDOWS:
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)


def download_lock():
    """Shared by the web app, scheduler and profile restore."""
    return _file_lock("download.lock")


def abstracts_lock():
    """The slow background search has its own slot so it cannot block a daily fetch."""
    return _file_lock("abstracts.lock")


def journals_lock():
    """Serialize brief CSV updates across the web app and scheduled fetches."""
    return _file_lock("journals.lock", wait=True)


def _state_file() -> Path:
    return db.DB_PATH.parent / "auto_fetch_state.json"


def parse_time(text) -> tuple[int, int] | None:
    """'8:05' or '08:05' -> (8, 5); None if it is not a valid time of day."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})\s*", str(text or ""))
    if not m:
        return None
    hour, minute = int(m[1]), int(m[2])
    return (hour, minute) if hour < 24 and minute < 60 else None


def wait_for_daily_time() -> None:
    """Wait for a later configured time if Windows still uses an earlier trigger.

    Only the windowless launcher waits. Limit this to an hour so two hours
    of the task's three-hour budget remain for the download and background work.
    """
    if not WINDOWS or Path(sys.executable).name.lower() != "pythonw.exe" or len(sys.argv) != 1:
        return
    path = HERE / "config.json"
    while True:
        try:
            cfg = json.loads(path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            return
        at = parse_time(cfg.get("auto_fetch_time")) if isinstance(cfg, dict) else None
        if not at:
            return
        now = datetime.now()
        start = now.replace(hour=at[0], minute=at[1], second=0, microsecond=0)
        remaining = (start - now).total_seconds()
        if not 0 < remaining <= 3600:
            return
        # Recheck local time after sleep or a settings change without holding any lock.
        time.sleep(min(60, remaining))


def last_run() -> str | None:
    try:
        return json.loads(_state_file().read_text(encoding="utf-8")).get("last_run")
    except (OSError, ValueError):
        return None


def mark_run(day: date | None = None) -> None:
    _state_file().parent.mkdir(exist_ok=True)
    _state_file().write_text(json.dumps({"last_run": (day or date.today()).isoformat()}), encoding="utf-8")


# ---- Windows Task Scheduler --------------------------------------------------------------

def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True)


def _quote(text: str) -> str:
    """For use inside a PowerShell single-quoted string."""
    return text.replace("'", "''")


def _interpreter() -> str:
    """pythonw.exe runs without a console window; fall back to python.exe."""
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    return str(windowless if windowless.exists() else exe)


def install_script(at: str) -> str:
    """The PowerShell that creates (or replaces) the daily task."""
    t = parse_time(at)
    if t is None:
        raise ValueError(f"'{at}' is not a valid time (use HH:MM)")
    return (
        f"$a = New-ScheduledTaskAction -Execute '{_quote(_interpreter())}' "
        f"-Argument '\"{_quote(str(HERE / 'fetch_now.py'))}\"' -WorkingDirectory '{_quote(str(HERE))}'; "
        f"$t = New-ScheduledTaskTrigger -Daily -At '{t[0]:02d}:{t[1]:02d}'; "
        # the cmdlet writes the time with its UTC offset ("synchronize across time zones"), so after a
        # daylight-saving change the task ran an hour early or late: keep the plain local time instead
        f"$t.StartBoundary = (Get-Date -Hour {t[0]} -Minute {t[1]} -Second 0).ToString('yyyy-MM-ddTHH:mm:ss'); "
        # StartWhenAvailable: if the PC was off at that time, run as soon as it is on again
        "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries "
        "-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3); "
        f"Register-ScheduledTask -TaskName '{_quote(TASK_NAME)}' -Action $a -Trigger $t -Settings $s -Force | Out-Null"
    )


def task_installed() -> bool | None:
    """True/False, or None if there is no scheduler (no Task Scheduler on Windows, no cron elsewhere)."""
    if not WINDOWS:
        lines = _crontab()
        return None if lines is None else any(CRON_MARK in line for line in lines)
    try:
        # The old task still launches fetch_now.py if Windows denied the name change.
        return any(_run(["schtasks", "/Query", "/TN", name]).returncode == 0
                   for name in (TASK_NAME, OLD_TASK_NAME))
    except OSError:
        return None


def _launcher() -> Path:
    # schtasks limits the command to 261 characters and the project path is long, so the task
    # points to a tiny launcher in a short path that runs the real command.
    return Path.home() / ".arxiv-radar" / "fetch_now.cmd"


def _install_with_schtasks(at: str) -> subprocess.CompletedProcess:
    """The classic way: works for a normal user where the PowerShell cmdlet is refused."""
    t = parse_time(at)
    launcher = _launcher()
    launcher.parent.mkdir(exist_ok=True)
    launcher.write_text(
        f'@echo off\r\ncd /d "{HERE}"\r\n"{_interpreter()}" "{HERE / "fetch_now.py"}"\r\n', encoding="utf-8")
    return _run(["schtasks", "/Create", "/TN", TASK_NAME, "/SC", "DAILY", "/ST", f"{t[0]:02d}:{t[1]:02d}",
                 "/TR", f'"{launcher}"', "/F"])


def _said(r: subprocess.CompletedProcess) -> str:
    return (r.stderr or r.stdout or "").strip() or "(no message)"


def _log_failure(details: str) -> None:
    """Full details of a failed install, in data/task_install.log, for troubleshooting."""
    try:
        path = db.DB_PATH.parent / "task_install.log"
        path.parent.mkdir(exist_ok=True)
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"--- {datetime.now():%Y-%m-%d %H:%M:%S}  user={getpass.getuser()}\n"
                    f"python={sys.executable}\nproject={HERE}\n{details}\n")
    except OSError:
        pass


def install_task(at: str) -> str:
    if not WINDOWS:
        return _install_cron(at)
    script = install_script(at)  # also validates the time
    t = parse_time(at)
    when = f"every day at {t[0]:02d}:{t[1]:02d}, with the app closed"
    r1 = _run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script])
    if r1.returncode == 0:
        return (f"Task installed: {when}. The PC must be on and you signed in; "
                "if it was off, it runs as soon as it is on again.")
    r2 = _install_with_schtasks(at)
    if r2.returncode == 0:
        return (f"Task installed with the classic method: {when}. The PC must be on and you signed in. "
                "If it is off at that time, Windows may skip that day.")
    _log_failure(f"PowerShell (exit {r1.returncode}): {_said(r1)}\nschtasks (exit {r2.returncode}): {_said(r2)}")
    raise RuntimeError(f"PowerShell said: {_said(r1)[:400]}  |  schtasks said: {_said(r2)[:400]}")


def remove_task() -> str:
    if not WINDOWS:
        lines = _crontab()
        if lines is None:
            raise RuntimeError("cron is not installed on this computer")
        _write_crontab([line for line in lines if CRON_MARK not in line])
        return "Task removed."
    r = _run(["schtasks", "/Delete", "/TN", TASK_NAME, "/F"])
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or "could not remove the task")
    return "Task removed."


def rename_old_task(at: str) -> bool:
    """The task of the app's old name (arXiv Radar) becomes the new one, at the same time. True if it was there."""
    if not WINDOWS:
        return False  # the app was renamed before it ran on Linux
    try:
        if _run(["schtasks", "/Query", "/TN", OLD_TASK_NAME]).returncode != 0:
            return False
    except OSError:
        return False
    install_task(at)  # the new one first: if this fails, the old one keeps working
    _run(["schtasks", "/Delete", "/TN", OLD_TASK_NAME, "/F"])
    return True


# ---- cron (Linux, macOS) ------------------------------------------------------------------
# Two lines in your crontab, both ending with CRON_MARK: one every day at the chosen time, and one when the
# computer starts (@reboot) that fetches only if today's run was missed because the computer was off
# (fetch_now.py --if-missed). cron does not run what it missed while the laptop was asleep; the next run then
# catches up the missed days by itself (see "Missed days are caught up" in the README).

def _crontab() -> list[str] | None:
    """The lines of your crontab ([] if you have none yet), or None if cron is not installed."""
    try:
        r = subprocess.run(["crontab", "-l"], capture_output=True, text=True)
    except OSError:
        return None
    return r.stdout.splitlines() if r.returncode == 0 else []  # "no crontab for <user>": empty


def _write_crontab(lines: list[str]) -> None:
    r = subprocess.run(["crontab", "-"], input="".join(line + "\n" for line in lines), capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(_said(r))


def cron_lines(at: str) -> list[str]:
    t = parse_time(at)
    if t is None:
        raise ValueError(f"'{at}' is not a valid time (use HH:MM)")
    run = f'cd "{HERE}" && "{sys.executable}" fetch_now.py'
    return [f"{t[1]} {t[0]} * * * {run} >/dev/null 2>&1 {CRON_MARK}",
            f"@reboot sleep 120 && {run} --if-missed >/dev/null 2>&1 {CRON_MARK}"]


def _install_cron(at: str) -> str:
    lines = _crontab()
    if lines is None:
        raise RuntimeError("cron is not installed on this computer (for example: sudo apt install cron)")
    new = cron_lines(at)  # also validates the time
    _write_crontab([line for line in lines if CRON_MARK not in line] + new)
    t = parse_time(at)
    return (f"Task installed (cron): every day at {t[0]:02d}:{t[1]:02d}, with the app closed. If the computer was "
            "off at that time, it runs when the computer starts again.")
