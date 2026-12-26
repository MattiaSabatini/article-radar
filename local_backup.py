"""Small local snapshots of the profile. No uploads, credentials, or network lookups."""
from __future__ import annotations

import json
import re
import tempfile
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote

import config_file
import db
import feedback

# Keep the ZIP and JSON layout readable by previous releases. Minimal Python builds
# without the optional bz2 module can still create standard Deflate backups.
try:
    import bz2
except ImportError:
    COMPRESSION = zipfile.ZIP_DEFLATED
else:
    COMPRESSION = zipfile.ZIP_BZIP2

KEEP = 3
PERIOD = timedelta(days=7)
HISTORY = ("votes", "seeds", "sent", "later", "bookmarks")
STAMP = "radar-%Y%m%d-%H%M%S-%f.zip"
NAME = re.compile(r"radar-\d{8}-\d{6}-\d{6}\.zip")


def directory() -> Path:
    folder = db.DB_PATH.parent / "backups"
    if folder.resolve() != db.DB_PATH.parent.resolve() / "backups":
        raise ValueError("The backups folder must be inside the local data folder.")
    return folder


def available() -> list[Path]:
    folder = directory()
    if not folder.exists():
        return []
    return sorted((p for p in folder.iterdir() if NAME.fullmatch(p.name)
                   and not p.is_symlink() and p.is_file()), reverse=True)


def timestamp(path: Path) -> datetime:
    return datetime.strptime(path.name, STAMP).replace(tzinfo=timezone.utc)


def _snapshot(c) -> dict:
    def rows(sql):
        return [list(row) for row in c.execute(sql)]

    data = db.DB_PATH.parent
    journals = data / "journals.csv"
    state = data / "digest_state.json"
    return {
        "version": 2,
        "votes": rows("SELECT paper_id,label,ts FROM votes ORDER BY paper_id"),
        "seeds": rows("SELECT paper_id,ts FROM seeds ORDER BY paper_id"),
        "bookmarks": rows("SELECT paper_id FROM bookmarks ORDER BY rowid"),
        "sent": rows("SELECT paper_id,sent_on FROM digest_sent ORDER BY paper_id"),
        "later": rows("SELECT id,later FROM papers WHERE later IS NOT NULL ORDER BY id"),
        "references": rows(
            "SELECT id,doi,arxiv_id,title FROM papers WHERE id IN ("
            "SELECT paper_id FROM votes UNION SELECT paper_id FROM seeds UNION SELECT paper_id FROM bookmarks UNION "
            "SELECT paper_id FROM digest_sent UNION SELECT id FROM papers WHERE later IS NOT NULL) ORDER BY id"),
        "journals": journals.read_text(encoding="utf-8-sig") if journals.exists() else None,
        "last_sent": json.loads(state.read_text(encoding="utf-8")).get("last_sent") if state.exists() else None,
    }


def _read(path: Path) -> dict:
    with zipfile.ZipFile(path) as archive:
        if archive.namelist() != ["profile.json"] or archive.getinfo("profile.json").file_size > 128 * 1024**2:
            raise ValueError("Unexpected backup contents.")
        data = json.loads(archive.read("profile.json"))  # also checks the ZIP checksum
    if not isinstance(data, dict) or data.get("version") not in (1, 2):
        raise ValueError("Unknown backup version.")
    fields = {"votes": 3, "seeds": 2, "sent": 2, "later": 2, "references": 4}
    if data["version"] == 2:
        fields["bookmarks"] = 1
    for key, width in fields.items():
        seen = set()
        if not isinstance(data.get(key), list):
            raise ValueError(f"Missing {key}.")
        for row in data[key]:
            if (not isinstance(row, list) or len(row) != width or not isinstance(row[0], str)
                    or not row[0] or row[0] in seen):
                raise ValueError(f"Invalid or duplicate entry in {key}.")
            seen.add(row[0])
            if key == "references":
                if any(v is not None and not isinstance(v, str) for v in row[1:]):
                    raise ValueError("Invalid paper reference.")
            elif key != "bookmarks":
                if key == "votes" and row[1] not in (-1, 1):
                    raise ValueError("Invalid vote.")
                datetime.fromisoformat(row[-1])
    if data["version"] == 2:
        references = {row[0] for row in data["references"]}
        if any(pid not in references for pid, in data["bookmarks"]):
            raise ValueError("Missing reference for a saved paper.")
    if data["last_sent"] is not None:
        date.fromisoformat(data["last_sent"])
    if data["journals"] is not None:
        lines = data["journals"].splitlines()
        if not lines or "name" not in lines[0].lower():
            raise ValueError("Invalid journals list.")
    return data


def _write(data: dict, now: datetime) -> Path:
    folder = directory()
    folder.mkdir(exist_ok=True)
    target = folder / now.strftime(STAMP)
    while target.exists() or target.is_symlink():
        now += timedelta(microseconds=1)
        target = folder / now.strftime(STAMP)
    with tempfile.NamedTemporaryFile(dir=folder, delete=False, suffix=".tmp") as f:
        tmp = Path(f.name)
    try:
        with zipfile.ZipFile(tmp, "w", compression=COMPRESSION, compresslevel=9) as archive:
            archive.writestr("profile.json", json.dumps(data, ensure_ascii=False, separators=(",", ":")))
        if _read(tmp) != data:
            raise ValueError("Backup verification failed.")
        tmp.replace(target)
    finally:
        tmp.unlink(missing_ok=True)
    return target


def _rotate() -> None:
    # Rotate only our own snapshots, after the new one has passed verification.
    for old in available()[KEEP:]:
        old.unlink()


def _due(now: datetime) -> bool:
    files = available()
    return not files or now - timestamp(files[0]) >= PERIOD


def weekly(now: datetime | None = None) -> Path | None:
    """Check at startup, hourly while running and before the scheduled download."""
    now = now or datetime.now(timezone.utc)
    if not _due(now):
        return None  # Most hourly checks need no database access.
    with db.db() as c:
        c.execute("BEGIN IMMEDIATE")  # serialize the app and scheduled task
        if not _due(now):  # Another process may have finished a backup while we waited.
            return None
        data = _snapshot(c)
        if not any(data[k] for k in HISTORY):
            return None  # a fresh installation must not rotate out someone's old profile
        path = _write(data, now)
        _rotate()
        return path


def _restore_rows(c, data: dict) -> int:
    """Reuse cached papers. Missing ones get a title-only entry until Fetch or Backfill finds them."""
    aliases = {}
    existing = set()
    for pid, doi, arxiv in c.execute("SELECT id,doi,arxiv_id FROM papers"):
        existing.add(pid)
        if doi:
            aliases["doi:" + doi] = pid
        if arxiv:
            aliases[arxiv] = pid
    aliases.update({pid: pid for pid in existing})
    missing = 0
    for pid, doi, arxiv, title in data["references"]:
        if pid in aliases:
            continue
        match = aliases.get(arxiv) or (doi and aliases.get("doi:" + doi))
        if match:
            aliases[pid] = match
            continue
        journal = pid.startswith(feedback.JOURNAL_PREFIXES)
        if pid.startswith("doi:"):
            url = "https://doi.org/" + quote(pid[4:])
        elif pid.startswith("oa:"):
            url = "https://openalex.org/" + quote(pid[3:])
        else:
            url = "https://arxiv.org/abs/" + quote(pid)
        c.execute("INSERT INTO papers(id,doi,arxiv_id,title,source,url,authors,abstract,categories,published,added) "
                  "VALUES(?,?,?,?,?,?,'','','','','')",
                  (pid, doi, arxiv, title or pid, "journal" if journal else "arxiv", url))
        missing += 1

    def mapped(key):
        return [(aliases.get(pid, pid), *values) for pid, *values in data[key]]

    c.execute("DELETE FROM votes")
    c.execute("DELETE FROM seeds")
    c.execute("DELETE FROM digest_sent")
    c.execute("UPDATE papers SET later=NULL WHERE later IS NOT NULL")
    c.executemany("INSERT INTO votes(paper_id,label,ts) VALUES(?,?,?)", mapped("votes"))
    c.executemany("INSERT INTO seeds(paper_id,ts) VALUES(?,?)", mapped("seeds"))
    c.executemany("INSERT INTO digest_sent(paper_id,sent_on) VALUES(?,?)", mapped("sent"))
    c.executemany("UPDATE papers SET later=? WHERE id=?", [(ts, pid) for pid, ts in mapped("later")])
    if data["version"] == 2:  # Older backups predate Read later. Keep the current list for those.
        c.execute("DELETE FROM bookmarks")
        c.executemany("INSERT OR IGNORE INTO bookmarks(paper_id) VALUES(?)", mapped("bookmarks"))
    return missing


def _replace(path: Path, content: bytes | None) -> None:
    if content is None:
        path.unlink(missing_ok=True)
        return
    config_file.replace(path, content)


def restore(name: str) -> dict:
    """Restore a verified local snapshot, retaining a recovery point for the current profile."""
    with feedback.profile_lock, db.db() as c:
        c.execute("BEGIN IMMEDIATE")
        files = available()
        path = next((p for p in files if p.name == name), None)
        if not path:
            raise ValueError("Select an existing local backup.")
        data = _read(path)
        before = _snapshot(c)
        missing = _restore_rows(c, data)
        recovery = None
        # A journal list can be the only customized part of a new profile.
        changed_files = any(before[k] is not None and before[k] != data[k]
                            for k in ("journals", "last_sent"))
        if before != data and (any(before[k] for k in HISTORY) or changed_files):
            # Keep the recovery copy first even if the PC clock went backwards.
            newest = timestamp(files[0]) + timedelta(microseconds=1)
            recovery = _write(before, max(datetime.now(timezone.utc), newest))
        changes = {
            "journals.csv": data["journals"].encode("utf-8-sig") if data["journals"] is not None else None,
            "digest_state.json": json.dumps({"last_sent": data["last_sent"]}).encode() if data["last_sent"] else None,
        }
        previous = {}
        try:
            for filename, content in changes.items():
                target = db.DB_PATH.parent / filename
                old = target.read_bytes() if target.exists() else None
                if old == content:
                    continue
                _replace(target, content)
                previous[target] = old
            c.commit()
        except Exception:
            for target, old in previous.items():
                _replace(target, old)
            if recovery:
                recovery.unlink(missing_ok=True)
            raise
        result = {"votes": len(data["votes"]), "seeds": len(data["seeds"]), "missing": missing,
                  "recovery": recovery.name if recovery else None}
        if recovery:
            try:
                _rotate()
            except OSError:
                result["warning"] = "Restored successfully. An older backup could not be removed."
        return result
