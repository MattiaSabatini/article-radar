"""The list of journals to follow, kept in a hand-editable CSV file.

  journals.csv   columns: enabled (1 = download, 0 = skip), name, id, days (optional)

The file is the single source of truth: the settings page reads and writes it, and every
download reads it again, so edits made by hand apply on the next Fetch new.
In the id column you can put an OpenAlex id (S123456789), an ISSN (1234-5678), or leave it
empty and the name is looked up on OpenAlex the first time.
The days column is how far back a download looks for that journal, at least. Leave it empty: the first download
of the journal measures it on OpenAlex (journals.measure_lookback) and writes it here. Some journals date their
papers by issue (the 1st of the month) and OpenAlex adds them days or weeks later, so each journal needs its own.
Clear the cell to measure it again, or type a number to set it yourself.
"""
from __future__ import annotations

import csv
import io
import re
from contextlib import contextmanager

import config_file
import db
import scheduler

FILE = db.DB_PATH.parent / "journals.csv"
_OFF = {"0", "false", "no", "n", "off", "x"}
MAX_DAYS = 365


def clean_days(value) -> int | None:
    """A look-back in days for one journal: a whole number from 1 to 365, or None (use the general minimum)."""
    try:
        n = int(float(str(value).strip()))  # "35", 35, 35.0 and "35.0" (Excel) all mean 35
    except (TypeError, ValueError, OverflowError):
        return None
    return min(MAX_DAYS, n) if n >= 1 else None


def encode(journals: list[dict]) -> bytes:
    stream = io.StringIO(newline="")
    w = csv.writer(stream)
    w.writerow(["enabled", "name", "id", "days"])
    w.writerows([1 if j.get("enabled", True) else 0, j["name"], j.get("id", ""), clean_days(j.get("days")) or ""]
                for j in journals)
    return stream.getvalue().encode("utf-8-sig")


@contextmanager
def editing():
    """Keep the same lock order for settings, first use and scheduled downloads."""
    with config_file.lock, scheduler.journals_lock():
        yield


def write(journals: list[dict]) -> None:
    with editing():
        config_file.replace(FILE, encode(journals))


def save_lookups(original: list[dict], updated: list[dict]) -> None:
    """Apply OpenAlex results only to rows the user has left unchanged."""
    with editing():
        content = FILE.read_bytes()
        current = decode(content)
        if current == original:
            merged = updated
        else:
            # Leave a concurrent spreadsheet edit with custom formatting intact.
            if encode(current) != content:
                return
            merged = current.copy()
            for old, new in zip(original, updated):
                # Row positions may have changed. Defer ambiguous duplicates to the next fetch.
                if old != new and original.count(old) == 1 and current.count(old) == 1:
                    merged[current.index(old)] = new
        if merged != current:
            config_file.replace(FILE, encode(merged), expected=content)


def read() -> list[dict]:
    return decode(FILE.read_bytes())


def decode(content: bytes) -> list[dict]:
    lines = content.decode("utf-8-sig").splitlines()
    if not lines:
        return []
    delim = max(",;\t", key=lines[0].count)  # Excel in some locales saves with ';'
    out = []
    for row in csv.DictReader(lines, delimiter=delim):
        row = {k.strip().lower(): (v or "").strip() for k, v in row.items() if k and not isinstance(v, list)}
        name, jid = row.get("name", ""), row.get("id", "")
        if not name and not jid:
            continue
        out.append({"name": name or jid, "id": jid, "mode": "all", "days": clean_days(row.get("days")),
                    "enabled": row.get("enabled", "1").lower() not in _OFF})
    return out


def load(defaults: list[dict]) -> list[dict]:
    """The current list. Creates the file from `defaults` the first time."""
    with config_file.lock:
        if not FILE.exists():
            with editing():
                if not FILE.exists():  # a concurrent first save may have won the lock
                    config_file.replace(FILE, encode(defaults))
        return read()


def is_resolved(jid: str) -> bool:
    return bool(re.fullmatch(r"S\d+", jid))
