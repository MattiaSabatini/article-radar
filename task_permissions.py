"""Windows Task Scheduler operations for this Radar. Elevation is opt-in per local GUI request."""
from __future__ import annotations

import csv
import os
import re
import subprocess
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

_can_prompt = ContextVar("local_schedule_change", default=False)
_changing = threading.Lock()


@contextmanager
def interactive(local: bool):
    """No prompts from startup, the command line, background jobs or a forwarded request."""
    if not _changing.acquire(blocking=False):
        raise RuntimeError("Another schedule change is pending. Finish it on the PC first.")
    token = _can_prompt.set(local)
    try:
        yield
    finally:
        _can_prompt.reset(token)
        _changing.release()


def _literal(value) -> str:
    text = str(value)
    if any(c in text for c in '"\r\n\0\u2018\u2019\u201a\u201b\u201c\u201d\u201e\u201f'):
        raise ValueError("Invalid path for the scheduled task.")
    return "'" + text.replace("'", "''") + "'"


def _system_dir() -> Path:
    return Path(os.environ["SystemRoot"]) / "System32"


def _user_sid() -> str:
    # Capture the original user before a different administrator might approve the prompt.
    result = subprocess.run([str(_system_dir() / "whoami.exe"), "/user", "/fo", "csv", "/nh"],
                            capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW)
    fields = next(csv.reader([result.stdout.decode("ascii", "replace").strip()]), [])
    if result.returncode or len(fields) != 2 or not re.fullmatch(r"S-1-[0-9-]+", fields[1]):
        raise RuntimeError("Could not identify the Windows account for this task.")
    return fields[1]


def script(names, directory, interpreter, legacy_launcher, trigger, *, retry=False):
    """Build the same narrowly scoped operation for the normal and approved attempts."""
    owner = _literal(_user_sid())
    allowed = ", ".join(_literal(name) for name in names)
    exe = _literal(interpreter)
    args = _literal(directory / "fetch_now.py")
    old = _literal(legacy_launcher)
    # Only use Windows modules, including when launched from a writable project folder.
    steps = [
        "$ErrorActionPreference = 'Stop'",
        "$env:PSModulePath = $PSHOME + '\\Modules'",
        "try {",
        f"$owner = {owner}",
        f"$names = @({allowed})",
        "$matchesFound = @(Get-ScheduledTask -TaskPath '\\' | Where-Object { $_.TaskName -in $names })",
        "if ($matchesFound.Count -gt 1) { exit 7 }",
        "$task = $matchesFound | Select-Object -First 1",
        f"$file = {args}",
        f"$exe = {exe}",
        "if ($task) {",
        "$id = $task.Principal.UserId",
        "if ($id -notlike 'S-1-*') { $id = ([System.Security.Principal.NTAccount]$id).Translate([System.Security.Principal.SecurityIdentifier]).Value }",
        "$action = $task.Actions[0]",
        "$same = $action.Execute -eq $exe -and $action.Arguments.Trim([char]34) -eq $file",
        f"$legacy = $action.Execute.Trim([char]34) -eq {old} -and !$action.Arguments",
        "if ($id -ne $owner -or $task.Principal.RunLevel -ne 'Limited' -or $task.Actions.Count -ne 1 -or !($same -or $legacy)) { exit 7 }",
        "}",
    ]
    if trigger is None:
        steps += [
            "if ($task) { Unregister-ScheduledTask -TaskPath '\\' -TaskName $task.TaskName -Confirm:$false }",
        ]
    else:
        steps += [
            trigger,
            "if ($task) {",
            "Set-ScheduledTask -TaskPath '\\' -TaskName $task.TaskName -Trigger $t | Out-Null",
            "} else {",
            f"$a = New-ScheduledTaskAction -Execute $exe -Argument ([char]34 + $file + [char]34) -WorkingDirectory {_literal(directory)}",
            "$p = New-ScheduledTaskPrincipal -UserId $owner -LogonType Interactive -RunLevel Limited",
            "$s = New-ScheduledTaskSettingsSet -StartWhenAvailable -AllowStartIfOnBatteries "
            "-DontStopIfGoingOnBatteries -ExecutionTimeLimit (New-TimeSpan -Hours 3)"
            + (" -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 15)" if retry else ""),
            "Register-ScheduledTask -TaskPath '\\' -TaskName $names[0] -Action $a -Principal $p -Trigger $t -Settings $s | Out-Null",
            "}",
        ]
    steps += [
        "} catch {",
        "if ($_.CategoryInfo.Category -eq 'PermissionDenied' -or $_.Exception -is [UnauthorizedAccessException] "
        "-or $_.Exception.HResult -eq -2147024891 -or $_.FullyQualifiedErrorId -match '0x80070005') { exit 5 }",
        "exit 1",
        "}",
        "exit 0",
    ]
    return "; ".join(steps)


def _powershell(command):
    system = _system_dir()
    exe = system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    return subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-Command", command],
                          cwd=system, capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW).returncode


def _approved_retry(command):
    # The privileged process only sees the fixed scheduler operation, never Python or a writable script.
    literal = _literal(command)
    return _powershell(
        "$ErrorActionPreference = 'Stop'; "
        f"$arguments = '-NoProfile -NonInteractive -Command ' + [char]34 + {literal} + [char]34; "
        "try { $p = Start-Process -FilePath ($PSHOME + '\\powershell.exe') -ArgumentList $arguments "
        "-WorkingDirectory ([Environment]::SystemDirectory) -Verb RunAs -WindowStyle Hidden -PassThru; "
        "$p.WaitForExit(); exit $p.ExitCode } catch { "
        "$cause = $_.Exception.GetBaseException(); "
        "if ($cause.NativeErrorCode -eq 1223 -or $cause.HResult -eq -2147023673) { exit 1223 }; exit 1 }"
    )


def apply(command):
    code = _powershell(command)
    if code == 5:
        if not _can_prompt.get():
            raise PermissionError("Windows needs approval. Use the schedule buttons on this PC.")
        code = _approved_retry(command)
    if code == 1223:
        raise PermissionError("Windows approval was canceled. The scheduled task was not changed.")
    if code == 7:
        raise RuntimeError("Another task or account uses this name. Check Windows Task Scheduler.")
    if code == 5:
        raise PermissionError("Windows denied the schedule change. Check your account permissions.")
    if code:
        raise RuntimeError("Windows could not change the task. Check Task Scheduler and try again.")
