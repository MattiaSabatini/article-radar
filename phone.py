"""Using Article Radar from the phone: server mode at sign-in, and sharing through Tailscale.

Both can be switched on and off from Settings > Phone (or with the .bat files and the README steps).
  server mode  the app keeps running in the background and starts when you sign in: a small .cmd in the
               Windows Startup folder, or a .desktop file in ~/.config/autostart on Linux (no administrator
               rights needed)
  sharing      `tailscale serve` makes the page reachable, over https, only from your own devices.
               News Radar uses the plain address (port 443), so Article Radar is on port 8443 of the same PC.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
PORT = 5000
HTTPS_PORT = 8443  # one of the ports `tailscale serve` accepts (443, 8443, 10000); 443 is News Radar's
WINDOWS = sys.platform == "win32"
if WINDOWS:
    STARTUP_FILE = Path(os.environ.get("APPDATA", "")) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / "Article Radar server.cmd"
else:  # the XDG autostart folder, read by every common Linux desktop at sign-in
    STARTUP_FILE = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "autostart" / "article-radar-server.desktop"
OLD_STARTUP_NAME = "arXiv Radar server.cmd"  # the app's name until November 2026 (Windows only)
TAILSCALE_GUIDE = "https://tailscale.com/download"
HTTPS_GUIDE = "https://tailscale.com/kb/1153/enabling-https"


def _pythonw() -> str:
    """The Python of the environment the app runs in, without a console window (pythonw.exe on Windows)."""
    if not WINDOWS:
        return sys.executable  # started from a desktop file or cron there is no terminal anyway
    exe = Path(sys.prefix) / "Scripts" / "pythonw.exe"
    return str(exe if exe.exists() else Path(sys.executable).with_name("pythonw.exe"))


# ---- server mode at sign-in ------------------------------------------------------------------

def autostart_installed() -> bool:
    return STARTUP_FILE.exists()


def install_autostart() -> None:
    STARTUP_FILE.parent.mkdir(parents=True, exist_ok=True)
    if not WINDOWS:
        STARTUP_FILE.write_text(
            "[Desktop Entry]\nType=Application\nName=Article Radar server\n"
            f"Exec=sh -c 'cd \"{HERE}\" && exec \"{_pythonw()}\" app.py --server'\n"
            f"Icon={HERE / 'static' / 'icon-192.png'}\nNoDisplay=true\nX-GNOME-Autostart-enabled=true\n", encoding="utf-8")
        return
    with open(STARTUP_FILE, "w", encoding="utf-8", newline="") as f:  # newline="": keep \r\n as written
        f.write(f'@echo off\r\ncd /d "{HERE}"\r\nstart "" "{_pythonw()}" app.py --server\r\n')


def remove_autostart() -> None:
    try:
        STARTUP_FILE.unlink()
    except FileNotFoundError:
        pass


# ---- Tailscale -----------------------------------------------------------------------------

def _tailscale() -> str | None:
    exe = shutil.which("tailscale")
    if exe:
        return exe
    default = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"
    return str(default) if default.exists() else None


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, capture_output=True, text=True, timeout=60,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def tailscale_status() -> dict:
    """What the Settings page shows: is Tailscale there, is HTTPS on, is the radar shared, at which address."""
    exe = _tailscale()
    if not exe:
        return {"installed": False}
    out = {"installed": True, "online": False, "https": False, "url": None, "sharing": False}
    try:
        st = json.loads(_run([exe, "status", "--json"]).stdout or "{}")
    except (ValueError, OSError, subprocess.SubprocessError):
        return out
    me = st.get("Self") or {}
    name = (me.get("DNSName") or "").rstrip(".")
    out.update(online=bool(me.get("Online")) and st.get("BackendState") == "Running",
               https=bool(st.get("CertDomains")), url=f"https://{name}:{HTTPS_PORT}" if name else None,
               devices=sum(1 for p in (st.get("Peer") or {}).values()) + 1)
    try:
        out["sharing"] = f"127.0.0.1:{PORT}" in _run([exe, "serve", "status"]).stdout
    except (OSError, subprocess.SubprocessError):
        pass
    return out


def share(on: bool) -> str:
    """Switch `tailscale serve` for the radar on or off. Returns a message; raises with Tailscale's own words."""
    exe = _tailscale()
    if not exe:
        raise RuntimeError("Tailscale is not installed on this PC (see the guide below).")
    args = ([exe, "serve", "--bg", f"--https={HTTPS_PORT}", str(PORT)] if on
            else [exe, "serve", f"--https={HTTPS_PORT}", "off"])  # only this port: News Radar stays shared
    r = _run(args)
    if r.returncode != 0:
        said = (r.stderr or r.stdout or "tailscale serve failed").strip()[:400]
        if not WINDOWS and ("denied" in said.lower() or "permission" in said.lower()):
            # on Linux tailscale needs root, unless you allow your user once
            said += "  →  Run once in a terminal: sudo tailscale set --operator=$USER  , then try again."
        raise RuntimeError(said)
    return "Shared on your Tailscale devices." if on else "No longer shared through Tailscale."
