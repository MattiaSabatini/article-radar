"""The Article Radar icon on the desktop: a shortcut with the red radar symbol that opens the app.

It is offered on the welcome page of the first start, and made (again) with the button in Settings > Desktop icon. Double-click: opens the page; if the app is not
running yet it starts it without a console window (like run.bat, minus the update of the packages).
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import phone

HERE = Path(__file__).parent
NAME = "Article Radar.lnk"
OLD_NAME = "arXiv Radar.lnk"  # the app's name until November 2026
ICON = HERE / "static" / "icon.ico"


def _powershell(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=60,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def desktop() -> Path:
    """The desktop folder (also when OneDrive moved it)."""
    r = _powershell("[Environment]::GetFolderPath('Desktop')")
    path = (r.stdout or "").strip()
    return Path(path) if path else Path.home() / "Desktop"


def path() -> Path:
    return desktop() / NAME


def exists() -> bool:
    return path().exists()


def create() -> Path:
    """Make (or remake) the shortcut. Returns where it is; raises with Windows' own words."""
    q = lambda s: str(s).replace("'", "''")  # PowerShell single-quoted string
    target = path()
    r = _powershell(
        f"$s = (New-Object -ComObject WScript.Shell).CreateShortcut('{q(target)}'); "
        f"$s.TargetPath = '{q(phone._pythonw())}'; "
        f"$s.Arguments = '\"{q(HERE / 'app.py')}\"'; "
        f"$s.WorkingDirectory = '{q(HERE)}'; "
        f"$s.IconLocation = '{q(ICON)},0'; "
        "$s.Description = 'Article Radar: new papers ranked for you'; "
        "$s.Save()")
    if r.returncode != 0 or not target.exists():
        raise RuntimeError((r.stderr or r.stdout or "could not create the shortcut").strip()[:400])
    return target
