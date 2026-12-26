"""Store votes in SQLite and keep one short-lived undo action in memory."""
from __future__ import annotations

import sqlite3
import threading
import time
import uuid
from typing import NamedTuple

import db

profile_lock = threading.RLock()
JOURNAL_PREFIXES = ("doi:", "oa:")
UNDO_SECONDS = 5


class VoteChange(NamedTuple):
    token: str
    deadline: float
    pid: str
    before: sqlite3.Row | None
    after: sqlite3.Row | None


_last_vote: VoteChange | None = None


def _vote_row(c, pid):
    return c.execute("SELECT rowid,label,ts FROM votes WHERE paper_id=?", (pid,)).fetchone()


def record_vote(pid: str, label: int) -> VoteChange | None:
    """Commit immediately. Only the most recent change can be undone."""
    global _last_vote
    with profile_lock:
        with db.db() as c:
            c.execute("BEGIN IMMEDIATE")
            before = _vote_row(c, pid)
            if label == (before["label"] if before else 0):
                return None
            if label == 0:
                c.execute("DELETE FROM votes WHERE paper_id=?", (pid,))
            else:
                c.execute("INSERT INTO votes(paper_id,label) VALUES(?,?) "
                          "ON CONFLICT(paper_id) DO UPDATE SET label=excluded.label, ts=CURRENT_TIMESTAMP",
                          (pid, label))
            after = _vote_row(c, pid)
        _last_vote = VoteChange(uuid.uuid4().hex, time.monotonic() + UNDO_SECONDS, pid, before, after)
        return _last_vote


def undo_vote(token: str) -> bool:
    """Restore the vote and its original date and tie-break order. Never overwrite a newer edit."""
    global _last_vote
    with profile_lock:
        change = _last_vote
        if not change or token != change.token:
            return False
        _last_vote = None
        if time.monotonic() >= change.deadline:
            return False
        with db.db() as c:
            c.execute("BEGIN IMMEDIATE")
            if _vote_row(c, change.pid) != change.after:
                return False
            if change.before is None:
                c.execute("DELETE FROM votes WHERE paper_id=?", (change.pid,))
            else:
                rowid, label, ts = change.before
                if change.after is None:
                    # The old row was removed. Its rowid may have been reused by another writer.
                    if c.execute("SELECT 1 FROM votes WHERE rowid=?", (rowid,)).fetchone():
                        return False
                    c.execute("INSERT INTO votes(rowid,paper_id,label,ts) VALUES(?,?,?,?)",
                              (rowid, change.pid, label, ts))
                else:
                    c.execute("UPDATE votes SET label=?,ts=? WHERE paper_id=?", (label, ts, change.pid))
        return True
