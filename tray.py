"""The radar icon next to the clock (Windows notification area), shown while Article Radar runs as a server.

Click: opens Article Radar in the browser. Right click: Open, Fetch new now, Quit. If the icon is there, the
server is on (also for the phone). It needs the pystray package; without it the server just runs without icon.
The icon is the News Radar one in University of Padua red, to tell the two apart.
"""
from __future__ import annotations

import os
import threading
import webbrowser
from pathlib import Path

ICON_FILE = Path(__file__).parent / "static" / "icon-192.png"
_icon = None  # the icon on screen, if any


def start(url: str, fetch_now, describe, before_quit=lambda: None) -> bool:
    """Show the icon in a background thread. fetch_now() starts a download; describe() -> tooltip text;
    before_quit() runs before Quit stops the server. Returns False if the icon cannot be shown
    (pystray or Pillow missing, no desktop session). Showing it twice does nothing."""
    global _icon
    if _icon is not None:
        return True
    try:
        import pystray
        from PIL import Image
    except ImportError:
        return False

    def open_page(icon=None, item=None):
        webbrowser.open(url)

    def fetch(icon, item):
        fetch_now()

    def quit_server(icon, item):
        icon.stop()
        before_quit()
        os._exit(0)  # stops the whole server; it starts again at the next sign-in (server mode)

    def refresh_tooltip(icon):
        icon.visible = True
        stop = threading.Event()
        while not stop.wait(30):  # keep the tooltip (last fetch, status) fresh
            try:
                icon.title = describe()[:120]
            except Exception:
                pass

    icon = pystray.Icon(
        "article-radar", Image.open(ICON_FILE), describe()[:120],
        menu=pystray.Menu(
            pystray.MenuItem("Open Article Radar", open_page, default=True),  # default = what a click does
            pystray.MenuItem("Fetch new now", fetch),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit (until next sign-in)", quit_server),
        ))
    _icon = icon
    threading.Thread(target=lambda: icon.run(setup=refresh_tooltip), daemon=True).start()
    return True


def stop() -> None:
    """Remove the icon (server mode switched off in an app opened from run.bat)."""
    global _icon
    if _icon is not None:
        _icon.stop()
        _icon = None
