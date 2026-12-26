"""Local threaded server. Only the tray menu can request a restart."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from pathlib import Path

from werkzeug.serving import make_server
from werkzeug.wrappers import Response

restart_requested = threading.Event()


def launch_replacement() -> None:
    """Reuse the active virtual environment, including pythonw and server mode."""
    script = Path(__file__).resolve().with_name("app.py")
    args = [sys.executable, str(script), *sys.argv[1:]]
    if "--server" not in args and "--no-browser" not in args:
        args.append("--no-browser")
    flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    subprocess.Popen(args, cwd=script.parent, close_fds=True, creationflags=flags)


def serve(app, port: int, status: dict) -> None:
    """Drain writes and foreground jobs before releasing the port for the new process."""
    lock = threading.Lock()
    writes = 0
    closing = False

    def dispatch(environ, start_response):
        nonlocal writes
        # Do not wait for long-lived GETs such as the browser's /api/alive stream.
        if environ["REQUEST_METHOD"] != "POST":
            return app(environ, start_response)
        with lock:
            if closing:
                retry = Response('{"error":"Restarting. Please try again."}', status=503, mimetype="application/json")
                return retry(environ, start_response)
            writes += 1
        try:
            return app(environ, start_response)
        finally:
            with lock:
                writes -= 1

    while True:
        with make_server("127.0.0.1", port, dispatch, threaded=True) as server:
            server.timeout = 0.25
            try:
                while True:
                    if restart_requested.is_set():
                        with lock:
                            if not writes and not status.get("running"):
                                closing = True
                                break
                    server.handle_request()
            except KeyboardInterrupt:
                return
        # Close the listener first. Otherwise the replacement sees an existing
        # instance on its port and exits without starting the updated code.
        try:
            launch_replacement()
        except OSError as exc:
            status["error"] = f"Could not restart ({type(exc).__name__}). Try again."
            with lock:
                closing = False
                restart_requested.clear()
            continue  # keep the original app and tray available if launching failed
        return
