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

import app
import db
import digest
import highlight
import local_backup
import pipeline
import scheduler


def missed_today(now: datetime | None = None) -> bool:
    """The daily time has passed and there was no run today."""
    now = now or datetime.now()
    t = scheduler.parse_time(app.load_config()["auto_fetch_time"]) or (12, 0)
    return scheduler.last_run() != now.date().isoformat() and (now.hour, now.minute) >= t


def main() -> int:
    db.init()
    if "--if-missed" in sys.argv and not missed_today():
        return 0
    backup_note = ""
    try:
        saved = local_backup.weekly()
        if saved:
            backup_note = f" | local backup {saved.name}"
    except Exception as e:
        backup_note = f" | local backup ERROR ({type(e).__name__})"
    try:
        app.job_update(automatic=True)  # the automatic task also does the weekly deep pass
        message, ok = app.status["message"], True
        scheduler.mark_run()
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
    with open(db.DB_PATH.parent / "auto_fetch.log", "a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M}  {message}\n")
    print(message)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
