"""Access to the local SQLite database."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

DB_PATH = Path(__file__).parent / "data" / "papers.db"


@contextmanager
def db():
    DB_PATH.parent.mkdir(exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def ranking_revision(c: sqlite3.Connection) -> bytes:
    return c.execute("SELECT revision FROM ranking_state WHERE id=1").fetchone()[0]


def arxiv_aliases(c: sqlite3.Connection) -> dict[str, str]:
    return unique_aliases(dict(c.execute("SELECT id, arxiv_id FROM papers")))


def unique_aliases(arxiv_ids: dict) -> dict[str, str]:
    """Reverse the archive's ID -> arXiv ID links, skipping primary keys and ambiguous links."""
    aliases, ambiguous = {}, set()
    for pid, aid in arxiv_ids.items():
        if not aid or aid in arxiv_ids:
            continue
        if aid in aliases:
            ambiguous.add(aid)
        aliases[aid] = pid
    for aid in ambiguous:
        del aliases[aid]
    return aliases


def _init_ranking_state(c: sqlite3.Connection) -> None:
    """Track only ranking inputs. Triggers also see commits from the separate scheduled task."""
    c.execute("CREATE TABLE IF NOT EXISTS ranking_state(id INTEGER PRIMARY KEY CHECK(id=1), revision BLOB NOT NULL)")
    c.execute("INSERT OR IGNORE INTO ranking_state VALUES(1, randomblob(16))")
    for table, columns in (("papers", ("id", "embedding")), ("votes", ("paper_id", "label")),
                           ("seeds", ("paper_id",))):
        changed = " OR ".join(f"OLD.{col} IS NOT NEW.{col}" for col in columns)
        for event in ("INSERT", "DELETE", "UPDATE"):
            action = event
            condition = ""
            if event == "UPDATE":
                action += " OF " + ", ".join(columns)
                condition = "WHEN " + changed
            c.execute(f"CREATE TRIGGER IF NOT EXISTS ranking_{table}_{event} AFTER {action} ON {table} "
                      f"{condition} BEGIN UPDATE ranking_state SET revision=randomblob(16) WHERE id=1; END")


def init():
    with db() as c:
        c.executescript(
            """
            CREATE TABLE IF NOT EXISTS papers(
                id TEXT PRIMARY KEY,
                title TEXT, authors TEXT, abstract TEXT,
                published TEXT, categories TEXT, url TEXT,
                embedding BLOB
            );
            CREATE TABLE IF NOT EXISTS votes(
                paper_id TEXT PRIMARY KEY,
                label INTEGER NOT NULL,          -- 1 = liked, -1 = discarded
                ts TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS seeds(     -- starting papers, always positive
                paper_id TEXT PRIMARY KEY,
                ts TEXT DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS bookmarks( -- Read later, independent of votes and ranking
                paper_id TEXT PRIMARY KEY NOT NULL
            );
            CREATE TABLE IF NOT EXISTS digest_sent(  -- papers already in a digest: never sent twice
                paper_id TEXT PRIMARY KEY,
                sent_on TEXT
            );
            """
        )
        # columns added later (journals support); also upgrades existing databases
        cols = {r["name"] for r in c.execute("PRAGMA table_info(papers)")}
        for col, ddl in (
            ("source", "TEXT DEFAULT 'arxiv'"),   # 'arxiv' or 'journal'
            ("journal", "TEXT"),
            ("doi", "TEXT"),
            ("arxiv_id", "TEXT"),                 # arXiv version of a journal paper, if known
            ("abs_tries", "INTEGER DEFAULT 0"),   # attempts to find a missing abstract
            # when the paper reached the radar. The New tab is based on this, not on the submission date:
            # arXiv announces a paper a day or more after it was submitted
            ("added", "TEXT"),
            ("hl", "TEXT"),                       # key sentence of the abstract, see highlight.py
            ("later", "TEXT"),                    # when you moved it from New to Unvoted without voting
        ):
            if col not in cols:
                c.execute(f"ALTER TABLE papers ADD COLUMN {col} {ddl}")
        # papers stored before this column existed: the best guess is their own date
        c.execute("UPDATE papers SET added = published WHERE added IS NULL")
        _init_ranking_state(c)
