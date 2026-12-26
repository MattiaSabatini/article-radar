"""Hand-editable CSV files, a readable copy of the database.

  seeds.csv     columns: id, title            -> starting papers (always positive)
  feedback.csv  columns: label, id, title     -> your votes (1 = liked, -1 = discarded)

Every change made in the app rewrites the files; if you edit them by hand, the edits
are imported on the next request.

Votes rewrite feedback.csv a moment after the last one (export_soon), not at every click: the database
saves each vote at once, and the file, which holds every vote, is written once per burst of votes. While a
write is due, a small "feedback.pending" file marks that the database is ahead of the CSV, so that if the app
stops before writing it, the next start rebuilds the CSV from the database instead of importing a file that
is behind (which would delete the newest votes).
"""
from __future__ import annotations

import csv
import sqlite3
import threading
import time
import uuid
from typing import NamedTuple

import db
import fetch

profile_lock = threading.RLock()
EXPORT_DELAY = 2.0  # seconds after the last vote before feedback.csv is rewritten
JOURNAL_PREFIXES = ("doi:", "oa:")  # ids of journal papers (arXiv papers use the bare arXiv id)


class Store:
    def __init__(self, filename: str, kind: str):
        self.file = db.DB_PATH.parent / filename
        self.kind = kind  # "seeds" or "feedback"
        self.last_mtime = None  # file mtime after our last write/read
        self._timer = None  # a delayed export is due (export_soon)
        self._snapshot = None  # {id: label} as this program last wrote the file: hand edits are the difference

    @property
    def pending_file(self):
        return self.file.with_suffix(".pending")

    # ---- delayed export: one write per burst of votes -----------------------------------
    def export_soon(self, delay: float = EXPORT_DELAY) -> None:
        with profile_lock:
            if self._timer is not None:
                self._timer.cancel()
            try:
                self.pending_file.touch()
            except OSError:
                pass
            self._timer = threading.Timer(delay, self.flush)
            self._timer.daemon = True
            self._timer.start()

    def flush(self) -> None:
        """Write the file now if a delayed export is due (also called when the app quits)."""
        with profile_lock:
            if self._timer is None and not self.pending_file.exists():
                return
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None
            if not self.export():
                return  # keep the marker so a stale CSV cannot undo newer votes
            try:
                self.pending_file.unlink()
            except OSError:
                pass

    # ---- database <-> dict {id: label} -------------------------------------------------
    def _db_state(self, c) -> dict[str, int]:
        if self.kind == "seeds":
            return {r["paper_id"]: 1 for r in c.execute("SELECT paper_id FROM seeds")}
        return {r["paper_id"]: r["label"] for r in c.execute("SELECT paper_id, label FROM votes")}

    def _apply(self, c, pid: str, label: int | None) -> None:
        """label None = remove."""
        if self.kind == "seeds":
            if label is None:
                c.execute("DELETE FROM seeds WHERE paper_id=?", (pid,))
            else:
                c.execute("INSERT OR IGNORE INTO seeds(paper_id) VALUES(?)", (pid,))
        elif label is None:
            c.execute("DELETE FROM votes WHERE paper_id=?", (pid,))
        else:
            c.execute(
                "INSERT INTO votes(paper_id,label) VALUES(?,?) "
                "ON CONFLICT(paper_id) DO UPDATE SET label=excluded.label, ts=CURRENT_TIMESTAMP",
                (pid, label),
            )

    # ---- database -> file --------------------------------------------------------------
    def export(self) -> bool:
        with profile_lock:
            table, order = ("seeds s", "s.ts") if self.kind == "seeds" else ("votes s", "s.label DESC, s.ts")
            with db.db() as c:
                rows = c.execute(
                    f"SELECT {'1' if self.kind == 'seeds' else 's.label'} AS label, s.paper_id, p.title "
                    f"FROM {table} LEFT JOIN papers p ON p.id = s.paper_id ORDER BY {order}"
                ).fetchall()
            tmp = self.file.with_suffix("." + uuid.uuid4().hex + ".tmp")
            try:
                self.file.parent.mkdir(exist_ok=True)
                with open(tmp, "x", newline="", encoding="utf-8-sig") as f:
                    w = csv.writer(f)
                    if self.kind == "seeds":
                        w.writerow(["id", "title"])
                        w.writerows([r["paper_id"], r["title"] or ""] for r in rows)
                    else:
                        w.writerow(["label", "id", "title"])
                        w.writerows([r["label"], r["paper_id"], r["title"] or ""] for r in rows)
                tmp.replace(self.file)
                self.last_mtime = self.file.stat().st_mtime
                self._snapshot = {r["paper_id"]: int(r["label"]) for r in rows}
                return True
            except OSError:
                self.pending_file.touch()
                return False
            finally:
                tmp.unlink(missing_ok=True)

    # ---- file -> database ------------------------------------------------------------
    def _read(self) -> dict[str, int]:
        lines = self.file.read_text(encoding="utf-8-sig").splitlines()
        if not lines:
            return {}
        delim = max(",;\t", key=lines[0].count)  # Excel in some locales saves with ';'
        out = {}
        for row in csv.DictReader(lines, delimiter=delim):
            row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k and not isinstance(v, list)}
            raw = row.get("id", "")
            if raw.lower().startswith(JOURNAL_PREFIXES):  # journal paper: id is kept as written
                ids = [raw.lower() if raw.lower().startswith("doi:") else raw]
            else:
                ids = fetch.parse_ids(raw)
            if not ids:
                continue
            if self.kind == "seeds":
                out[ids[0]] = 1
                continue
            try:
                label = int(row.get("label", ""))
            except ValueError:
                continue
            if label in (1, -1):
                out[ids[0]] = label
        return out

    def sync(self) -> dict[str, int]:
        """Align the database with the file if it was edited by hand.
        Returns {id: label} for papers in the file that are not yet in the database (to download)."""
        with profile_lock:
            if self._timer is None and self.pending_file.exists():
                self.flush()  # the app stopped before writing the file: the database is the newer one
                return {}
            if not self.file.exists():
                self.export()
                return {}
            mtime = self.file.stat().st_mtime
            if mtime == self.last_mtime:
                return {}
            try:
                desired = self._read()
            except (OSError, UnicodeDecodeError, csv.Error):
                return {}  # file being edited or unreadable: touch nothing

            with db.db() as c:
                known = {r["id"] for r in c.execute("SELECT id FROM papers")}
                if self.kind == "seeds" and not desired.keys() <= known:
                    # Resolve hand-edited arXiv links before comparing them with the stored seed IDs.
                    aliases = db.arxiv_aliases(c)
                    desired = {aliases.get(pid, pid): label for pid, label in desired.items()}
                current = self._db_state(c)
                if not desired and current:
                    self.last_mtime = None  # file emptied by mistake: regenerate it
                    self.export()
                    return {}
                # apply only what was changed by hand: compared with what this program last wrote, so that
                # votes given since then (not in the file yet, a write is due) are kept; at start-up, the database
                base = self._snapshot if self._snapshot is not None else current
                for pid in set(base) - set(desired):
                    if pid in current:
                        self._apply(c, pid, None)
                for pid, label in desired.items():
                    if (pid in known or pid.startswith(JOURNAL_PREFIXES)) and base.get(pid) != label and current.get(pid) != label:
                        self._apply(c, pid, label)
            self.last_mtime = mtime
            self._snapshot = desired
            # Journal votes are already stored by ID, even if the paper arrives only on a later backfill.
            return {pid: l for pid, l in desired.items()
                    if pid not in known and not pid.startswith(JOURNAL_PREFIXES)}

    def apply_ids(self, labels: dict[str, int]) -> None:
        if not labels:
            return
        with db.db() as c:
            # The download may have merged an arXiv preprint into a journal record by title.
            aliases = db.arxiv_aliases(c)
            for pid, label in labels.items():
                self._apply(c, aliases.get(pid, pid), label)


SEEDS = Store("seeds.csv", "seeds")
FEEDBACK = Store("feedback.csv", "feedback")
STORES = (SEEDS, FEEDBACK)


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
            FEEDBACK._apply(c, pid, label or None)
            after = _vote_row(c, pid)
        FEEDBACK.export_soon()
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
                FEEDBACK._apply(c, change.pid, None)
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
        FEEDBACK.export_soon()
        return True


def sync_all() -> dict[str, dict[str, int]]:
    """Returns {kind: {id: label}} of papers to download, only for files with changes."""
    unknown = {s.kind: s.sync() for s in STORES}
    return {k: v for k, v in unknown.items() if v}


def export_all() -> None:
    for s in STORES:
        s.export()


def reset() -> None:
    for s in STORES:
        s.last_mtime = None
