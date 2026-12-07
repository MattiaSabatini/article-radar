"""The Article Radar icon on the desktop: a shortcut with the orange radar symbol that opens the app.

It is offered on the welcome page of the first start, and made (again) with the button in Settings > Desktop icon.
Double-click: opens the page; if the app is not running yet it starts it without a console window (like run.bat
or run.sh, minus the update of the packages).
  Windows  a .lnk on the desktop, made with PowerShell
  Linux    a .desktop file on the desktop and in the applications menu (~/.local/share/applications)
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import phone

HERE = Path(__file__).parent
WINDOWS = sys.platform == "win32"
NAME = "Article Radar.lnk" if WINDOWS else "article-radar.desktop"
OLD_NAME = "arXiv Radar.lnk"  # the app's name until November 2026 (Windows only)
ICON = HERE / "static" / ("icon.ico" if WINDOWS else "icon-512.png")
MENU = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "applications"


def _powershell(script: str) -> subprocess.CompletedProcess:
    return subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
                          capture_output=True, text=True, timeout=60,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def desktop() -> Path:
    """The desktop folder (also when OneDrive moved it on Windows, or it has a translated name on Linux)."""
    if not WINDOWS:
        try:  # xdg-user-dir knows the localized name, e.g. ~/Scrivania
            r = subprocess.run(["xdg-user-dir", "DESKTOP"], capture_output=True, text=True, timeout=10)
            if r.returncode == 0 and r.stdout.strip():
                return Path(r.stdout.strip())
        except OSError:
            pass
        return Path.home() / "Desktop"
    r = _powershell("[Environment]::GetFolderPath('Desktop')")
    path = (r.stdout or "").strip()
    return Path(path) if path else Path.home() / "Desktop"


def path() -> Path:
    """Where the icon is (Linux without a desktop folder: the applications menu entry)."""
    d = desktop()
    return d / NAME if WINDOWS or d.is_dir() else MENU / NAME


def exists() -> bool:
    return path().exists()


def create() -> Path:
    """Make (or remake) the shortcut. Returns where it is; raises with the system's own words."""
    if not WINDOWS:
        return _create_linux()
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


def _create_linux() -> Path:
    entry = ("[Desktop Entry]\nType=Application\nName=Article Radar\n"
             "Comment=New papers from arXiv and your journals, ranked for you\n"
             f"Exec=sh -c 'cd \"{HERE}\" && exec \"{phone._pythonw()}\" app.py'\n"
             f"Icon={ICON}\nTerminal=false\nCategories=Education;Science;\n")
    MENU.mkdir(parents=True, exist_ok=True)
    places = [MENU / NAME] + ([desktop() / NAME] if desktop().is_dir() else [])
    for p in places:
        p.write_text(entry, encoding="utf-8")
        p.chmod(0o755)  # a desktop file must be executable to be launched from the desktop
    if len(places) > 1 and shutil.which("gio"):  # GNOME also wants it marked as trusted
        subprocess.run(["gio", "set", str(places[1]), "metadata::trusted", "true"], capture_output=True)
    return places[-1]
