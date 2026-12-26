"""Fetch new papers without opening the web page. Run: python fetch_now.py

This is what the daily scheduled task runs (Windows Task Scheduler, or cron on Linux). It does the same as the
Fetch new button, then sends the digest (email and/or Telegram) if it is enabled and due, and appends a line to
data/auto_fetch.log.

--if-missed (cron, when the computer starts): only if today's run is due and has not happened yet, because the
computer was off at that time.
"""
from __future__ import annotations

import sys
from datetime import datetime

import scheduler

if __name__ == "__main__":
    # Wait before importing the app or reserving the download slot.
    scheduler.wait_for_daily_time()

import app
import db
import digest
import highlight
import local_backup
import pipeline


def missed_today(now: datetime | None = None) -> bool:
    """The daily time has passed and there was no run today."""
    now = now or datetime.now()
    t = scheduler.parse_time(app.load_config()["auto_fetch_time"]) or (12, 0)
    return scheduler.last_run() != now.date().isoformat() and (now.hour, now.minute) >= t


def _scheduled_fetch() -> tuple[str, bool]:
    """Keep the backup, fetch, completion record and digest under the same lock."""
    backup_note = ""
    try:
        saved = local_backup.weekly()
        if saved:
            backup_note = f" | local backup {saved.name}"
    except Exception as e:
        backup_note = f" | local backup ERROR ({type(e).__name__})"
    try:
        app.run_update_locked(automatic=True)  # the automatic task also does the weekly deep pass
        message, ok = app.status["message"], True
        scheduler.mark_run()
    except app.NoSourcesAvailable as e:
        # Leave the digest due for the next successful fetch.
        return f"ERROR {e}" + backup_note, False
    except Exception as e:
        message, ok = f"ERROR {type(e).__name__}: {e}", False
    message += backup_note
    # the digest goes out after the fetch, so it contains the newest papers; a failure here is only logged
    try:
        sent = digest.maybe_send(app.load_config())
        if sent:
            message += f" | {sent}"
    except Exception as e:
        message += f" | digest ERROR: {e}"
    return message, ok


def _log(message: str) -> None:
    with open(db.DB_PATH.parent / "auto_fetch.log", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M}  {message}\n")
    print(message)


def main() -> int:
    try:
        with scheduler.download_lock() as acquired:
            if not acquired:
                _log("Another download is running. Skipped this automatic fetch.")
                return 0
            if "--if-missed" in sys.argv and not missed_today():
                return 0
            db.init()
            message, ok = _scheduled_fetch()
    except OSError as exc:
        _log(f"ERROR {type(exc).__name__}: {exc}")
        return 1

    if not ok:
        _log(message)
        return 1
    # Background work can take hours. It must not reserve the main download slot.
    # the key sentence of the new abstracts, so the page shows them at once
    try:
        n = highlight.fill(app.load_config()["model"], max_minutes=30)
        message += f" | highlights: {n}"
    except Exception as e:
        message += f" | highlights ERROR: {e}"
    # then the slow part, that nobody waits for here: exact titles on arXiv for the missing abstracts
    try:
        r = pipeline.search_titles(app.load_config()["model"], max_minutes=120)
        message += f" | abstracts on arXiv: {r['found']} found, {r['searched']} searched" + (f" ({r['stopped']})" if r["stopped"] else "")
    except Exception as e:
        message += f" | abstract search ERROR: {e}"
    _log(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
