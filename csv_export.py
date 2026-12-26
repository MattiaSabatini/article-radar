"""Optional spreadsheet exports. Never import these files into a running profile."""
from __future__ import annotations

import csv
import io
from pathlib import Path

import config_file
import db
import journallist


QUERIES = {
    "feedback.csv": "SELECT v.label, v.paper_id AS id, p.title FROM votes v "
                    "LEFT JOIN papers p ON p.id=v.paper_id ORDER BY v.label DESC, v.ts, v.rowid",
    "seeds.csv": "SELECT s.paper_id AS id, p.title FROM seeds s "
                 "LEFT JOIN papers p ON p.id=s.paper_id ORDER BY s.ts, s.rowid",
    "bookmarks.csv": "SELECT b.paper_id AS id, p.title FROM bookmarks b "
                     "LEFT JOIN papers p ON p.id=b.paper_id ORDER BY b.rowid",
}
FILES = (*QUERIES, "journals.csv")


def _cell(value):
    # Treat article titles and other external text as text in spreadsheet programs.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def render(name: str, c) -> bytes:
    stream = io.StringIO(newline="")
    writer = csv.writer(stream)
    if name == "journals.csv":
        writer.writerow(["enabled", "name", "id", "days"])
        if journallist.FILE.exists():
            for journal in journallist.read():
                writer.writerow([int(journal["enabled"]), _cell(journal["name"]), _cell(journal["id"]),
                                 journal["days"] or ""])
    else:
        rows = c.execute(QUERIES[name])
        writer.writerow([field[0] for field in rows.description])
        writer.writerows([_cell(v) for v in row] for row in rows)
    return stream.getvalue().encode("utf-8-sig")


def export(folder: Path) -> None:
    """The legacy Windows command explicitly requests CSVs, even if old copies exist in data/."""
    if not db.DB_PATH.is_file():
        raise FileNotFoundError("Start Article Radar before exporting a profile.")
    with db.db() as c:
        c.execute("BEGIN")
        copies = {name: render(name, c) for name in FILES if name in QUERIES or journallist.FILE.exists()}
    for name, content in copies.items():
        config_file.replace(folder / name, content)


if __name__ == "__main__":
    export(Path(__file__).parent / "databackup")
