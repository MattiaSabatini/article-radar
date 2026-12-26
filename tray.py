"""The radar icon next to the clock (Windows notification area), shown while Article Radar runs as a server.

Click: starts a fetch and opens Article Radar. Right click: Open, Restart, Quit. If the icon is there, the
server is on (also for the phone). It needs the pystray package; without it the server just runs without icon.
The icon is the News Radar one in orange, to tell the two apart; it turns red while something needs a look
(a failed fetch, arXiv denying access...), and the tooltip says what.
"""
from __future__ import annotations

import os
import threading
import webbrowser
from pathlib import Path

ICON_FILE = Path(__file__).parent / "static" / "icon-192.png"
ERROR_ICON_FILE = Path(__file__).parent / "static" / "icon-error.png"
REFRESH_SECONDS = 10  # how often the colour and the tooltip are brought up to date
_icon = None  # the icon on screen, if any
_stop_refresh = None


def start(url: str, *, on_open, restart, describe, before_quit=lambda: None, problem=lambda: None) -> bool:
    """Show the icon in a background thread. on_open() requests a background download.
    restart() signals the server to relaunch the app.
    problem() -> what needs a look (the icon turns red and the tooltip says it), or None; before_quit() runs
    before Quit stops the server. Returns False if the icon cannot be shown (pystray or Pillow missing, no
    desktop session). Showing it twice does nothing."""
    global _icon, _stop_refresh
    if _icon is not None:
        return True
    try:
        import pystray
        from PIL import Image
    except ImportError:
        return False
    images = {False: Image.open(ICON_FILE), True: Image.open(ERROR_ICON_FILE)}

    def open_page(icon=None, item=None):
        on_open()  # Set the download status before the page starts polling.
        webbrowser.open(url)

    def restart_server(icon, item):
        restart()
        icon.title = describe()[:120]

    def quit_server(icon, item):
        stop()
        before_quit()
        os._exit(0)  # stops the whole server; it starts again at the next sign-in (server mode)

    stopped = threading.Event()

    def refresh(icon):
        shown = None
        if stopped.is_set():
            return
        icon.visible = True
        while not stopped.is_set():
            try:
                trouble = problem()
                if bool(trouble) != shown:  # change the picture only when the state changes
                    shown = bool(trouble)
                    icon.icon = images[shown]
                icon.title = (f"Article Radar: {trouble}" if trouble else describe())[:120]
            except Exception:
                pass
            stopped.wait(REFRESH_SECONDS)

    icon = pystray.Icon(
        "article-radar", images[False], describe()[:120],
        menu=pystray.Menu(
            pystray.MenuItem("Open Article Radar", open_page, default=True),  # default = what a click does
            pystray.MenuItem("Restart", restart_server),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Quit (until next sign-in)", quit_server),
        ))
    _icon, _stop_refresh = icon, stopped
    threading.Thread(target=lambda: icon.run(setup=refresh), daemon=True).start()
    return True


def stop() -> None:
    """Wake the tooltip thread before pystray waits for it to exit."""
    global _icon, _stop_refresh
    if _icon is not None:
        icon, stopped = _icon, _stop_refresh
        _icon, _stop_refresh = None, None
        stopped.set()
        icon.visible = False
        icon.stop()
