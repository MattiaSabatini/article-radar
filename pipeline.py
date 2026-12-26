"""Storing papers and computing the missing embeddings."""
import os
import re
import time
from datetime import datetime, timedelta, timezone

import numpy as np

import db as dbmod
import embed
import journals
from db import db

DEFAULTS = {"source": "arxiv", "journal": None, "doi": None, "arxiv_id": None}


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", title.lower())


def save_papers(papers: list[dict], mark_new: bool = True) -> int:
    """Insert papers not yet stored. Returns how many were new. A stored paper that had no abstract gets the
    abstract of a new download of it.

    A paper that is already stored (same id, same arXiv id, or same title) is not added
    twice: a journal version and its arXiv preprint end up as one record.

    mark_new: the papers count as "new to the radar" now (they show in the New tab). A backfill of old
    papers passes False, so they only go to the archive.
    """
    stamp = datetime.now(timezone.utc).isoformat()
    unique: dict[str, dict] = {}
    for p in papers:
        unique.setdefault(p["id"], {**DEFAULTS, **p})

    new = []
    with db() as c:
        known = {r["id"]: r["abstract"] for r in c.execute("SELECT id, abstract FROM papers")}
        by_title, restored = {}, {}
        for r in c.execute("SELECT id, title, added, doi, arxiv_id FROM papers"):
            # A local backup has just a title and identifiers until the source returns the paper.
            if r["added"] == "":
                restored[r["id"]] = r["id"]
                if r["doi"]:
                    restored["doi:" + r["doi"]] = r["id"]
                if r["arxiv_id"]:
                    restored[r["arxiv_id"]] = r["id"]
            key = _norm(r["title"])
            if len(key) >= 15:
                by_title.setdefault(key, r["id"])

        for p in unique.values():
            saved = restored.get(p["id"]) or restored.get(p["arxiv_id"])
            if saved:
                # Keep the original key so restored votes, seeds and digest history still refer to it.
                c.execute(
                    "UPDATE papers SET title=:title,authors=:authors,abstract=:abstract,published=:published,"
                    "added=:published,categories=:categories,url=:url,source=:source,journal=:journal,"
                    "doi=COALESCE(:doi,doi),arxiv_id=COALESCE(:arxiv_id,arxiv_id),embedding=NULL,hl=NULL "
                    "WHERE id=:saved AND added=''", {**p, "saved": saved})
                known[saved] = p["abstract"]
                continue
            if p["id"] in known:
                # downloaded again (every Fetch, the weekly deep pass): take the abstract if it was missing,
                # since OpenAlex often adds it days after the paper itself
                if p["abstract"] and not known[p["id"]]:
                    c.execute("UPDATE papers SET abstract=?, embedding=NULL, hl=NULL WHERE id=?", (p["abstract"], p["id"]))
                    known[p["id"]] = p["abstract"]
                continue
            key = _norm(p["title"])
            target = p["arxiv_id"] if p["arxiv_id"] in known else (by_title.get(key) if len(key) >= 15 else None)
            if target:  # same paper under another source: merge what is new
                c.execute(
                    "UPDATE papers SET journal=COALESCE(journal,?), doi=COALESCE(doi,?), "
                    "arxiv_id=COALESCE(arxiv_id,?) WHERE id=?",
                    (p["journal"], p["doi"], p["arxiv_id"] or (p["id"] if p["source"] == "arxiv" else None), target),
                )
                if p["abstract"] and not known[target]:
                    c.execute("UPDATE papers SET abstract=?, embedding=NULL, hl=NULL WHERE id=?", (p["abstract"], target))
                    known[target] = p["abstract"]
                continue
            p["added"] = stamp if mark_new else p["published"]
            new.append(p)
            known[p["id"]] = p["abstract"]
            if len(key) >= 15:
                by_title[key] = p["id"]

        c.executemany(
            "INSERT INTO papers(id,title,authors,abstract,published,categories,url,source,journal,doi,arxiv_id,added) "
            "VALUES(:id,:title,:authors,:abstract,:published,:categories,:url,:source,:journal,:doi,:arxiv_id,:added)",
            new,
        )
    return len(new)


def complete_abstracts(progress=None, title_limit: int = 0) -> int:
    """Try to find abstracts for journal papers that have none, the fast way (arXiv id given by OpenAlex,
    Semantic Scholar in bulk). Returns how many were found. The slow exact-title search on arXiv is
    search_titles, which runs in the background after a Fetch (title_limit > 0 still does it here)."""
    with db() as c:
        rows = c.execute(
            "SELECT id, title, doi, arxiv_id FROM papers WHERE source='journal' AND added<>'' "
            "AND (abstract IS NULL OR abstract='') AND COALESCE(abs_tries,0) < 2 "
            "ORDER BY published DESC"
        ).fetchall()
    if not rows:
        return 0
    found, tried = journals.lookup_abstracts(rows, title_limit=title_limit, progress=progress)
    with db() as c:
        for pid, text in found.items():
            c.execute("UPDATE papers SET abstract=?, embedding=NULL, hl=NULL WHERE id=?", (text, pid))
        for pid in tried - set(found):
            c.execute("UPDATE papers SET abs_tries=COALESCE(abs_tries,0)+1 WHERE id=?", (pid,))
    return len(found)


# --- the slow part, in the background: exact titles on arXiv ------------------------------------------------
TITLE_RETRY_AFTER_DAYS = 2     # a paper is searched twice, the second time at least this long after it arrived
TITLE_TRIES = 2
LOCK_STALE = 15 * 60           # an abstracts.lock older than this was left by a crash


def _titles_lock():
    return dbmod.DB_PATH.parent / "abstracts.lock"


def title_search_running() -> bool:
    try:
        return time.time() - _titles_lock().stat().st_mtime < LOCK_STALE
    except OSError:
        return False


def search_titles(model_name: str, max_minutes=None, should_stop=lambda: False, on_wait=None, progress=None) -> dict:
    """Search arXiv for the exact title of every journal paper still without an abstract, best match first,
    one request every 3 s (arXiv's rule), waiting when arXiv refuses. Each paper is searched at most twice,
    the second time only once it has been here for TITLE_RETRY_AFTER_DAYS days (an abstract that appears
    later); then it is left alone and ranked by its title. Only one search runs at a time (abstracts.lock).
    Returns {"searched", "found", "stopped"}."""
    import arxiv

    import rank  # here, because rank imports this module

    out = {"searched": 0, "found": 0, "stopped": ""}
    if title_search_running():
        out["stopped"] = "another search is running"
        return out
    lock = _titles_lock()
    lock.parent.mkdir(exist_ok=True)
    lock.write_text(str(os.getpid()), encoding="utf-8")

    def waiting(seconds):
        lock.touch()  # a long wait is not a crash
        if on_wait:
            on_wait(seconds)

    try:
        older = (datetime.now(timezone.utc) - timedelta(days=TITLE_RETRY_AFTER_DAYS)).isoformat()
        with db() as c:
            rows = c.execute(
                "SELECT id, title FROM papers WHERE source='journal' AND added<>'' AND (abstract IS NULL OR abstract='') "
                "AND (COALESCE(abs_tries,0) = 0 OR (abs_tries < ? AND added < ?)) ORDER BY published DESC",
                (TITLE_TRIES, older),
            ).fetchall()
        try:
            scores, _ = rank.score_all()
        except Exception:
            scores = {}
        rows = sorted(rows, key=lambda r: -scores.get(r["id"], 0.0))  # the most promising first
        client = arxiv.Client(delay_seconds=3, num_retries=0)
        start = time.time()
        for n, r in enumerate(rows, 1):
            if should_stop():
                out["stopped"] = "stopped"
                break
            if max_minutes is not None and time.time() - start >= max_minutes * 60:
                out["stopped"] = "time is up"
                break
            lock.touch()
            text = journals.title_lookup(client, r["title"], on_wait=waiting)
            if text is None:
                out["stopped"] = "arXiv kept refusing"
                break  # not counted: the paper is tried again next time
            with db() as c:
                if text:
                    c.execute("UPDATE papers SET abstract=?, embedding=NULL, hl=NULL WHERE id=?", (text, r["id"]))
                    out["found"] += 1
                else:
                    c.execute("UPDATE papers SET abs_tries=COALESCE(abs_tries,0)+1 WHERE id=?", (r["id"],))
            out["searched"] += 1
            if progress:
                progress(n, len(rows))
            if text and out["found"] % 20 == 0:
                embed_missing(model_name)  # so the papers get their new score while the search goes on
        if out["found"]:
            embed_missing(model_name)
        return out
    finally:
        try:
            lock.unlink()
        except OSError:
            pass


def embed_missing(model_name: str, progress=None, chunk: int = 64) -> int:
    with db() as c:
        rows = c.execute(
            "SELECT id, title, abstract FROM papers WHERE embedding IS NULL"
        ).fetchall()
    total = len(rows)
    for start in range(0, total, chunk):
        part = rows[start : start + chunk]
        vecs = embed.encode([f"{r['title']}. {r['abstract']}" for r in part], model_name)
        with db() as c:
            c.executemany(
                "UPDATE papers SET embedding=? WHERE id=?",
                [(v.tobytes(), r["id"]) for v, r in zip(vecs, part)],
            )
        if progress:
            progress(min(start + chunk, total), total)
    return total


def set_votes(ids: list[str], label: int) -> None:
    with db() as c:
        c.executemany(
            "INSERT INTO votes(paper_id,label) VALUES(?,?) "
            "ON CONFLICT(paper_id) DO UPDATE SET label=excluded.label, ts=CURRENT_TIMESTAMP",
            [(i, label) for i in ids],
        )


def add_seeds(ids: list[str]) -> None:
    with db() as c:
        c.executemany("INSERT OR IGNORE INTO seeds(paper_id) VALUES(?)", [(i,) for i in ids])


def load_embeddings(c=None) -> tuple[list[str], np.ndarray]:
    """Use the caller's read transaction when loading the ranking inputs together."""
    if c is None:
        with db() as connection:
            return load_embeddings(connection)
    rows = c.execute("SELECT id, embedding FROM papers WHERE embedding IS NOT NULL").fetchall()
    if not rows:
        return [], np.zeros((0, 0), dtype=np.float32)
    ids = [r["id"] for r in rows]
    return ids, np.stack([np.frombuffer(r["embedding"], dtype=np.float32) for r in rows])
