"""Storing papers and computing the missing embeddings."""
import re
import time
from datetime import datetime, timedelta, timezone

import numpy as np

import db as dbmod
import embed
import journals
import scheduler
from db import db

DEFAULTS = {"source": "arxiv", "journal": None, "doi": None, "arxiv_id": None}


def _norm(title: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", title.lower())


def save_papers(papers: list[dict], mark_new: bool = True) -> int:
    """Insert papers not yet stored. Returns how many were new. A stored paper that had no abstract gets the
    abstract of a new download of it.

    Match a journal paper and its preprint by exact ID, then by arXiv ID. Fall back
    to an unambiguous normalized title only when the identifiers do not conflict.

    mark_new: the papers count as "new to the radar" now (they show in the New tab). A backfill of old
    papers passes False, so they only go to the archive.
    """
    stamp = datetime.now(timezone.utc).isoformat()
    unique: dict[str, dict] = {}
    for p in papers:
        unique.setdefault(p["id"], {**DEFAULTS, **p})

    if not unique:
        return 0
    new = 0
    with db() as c:
        known, by_title, restored, arxiv_ids = {}, {}, {}, {}
        for r in c.execute("SELECT id, title, added, doi, arxiv_id, source, "
                           "COALESCE(abstract,'')<>'' AS has_abstract FROM papers"):
            known[r["id"]] = r["has_abstract"]
            arxiv_ids[r["id"]] = r["arxiv_id"] or (r["id"] if r["source"] == "arxiv" else None)
            # A local backup has just a title and identifiers until the source returns the paper.
            if r["added"] == "":
                restored[r["id"]] = r["id"]
                if r["doi"]:
                    restored["doi:" + r["doi"]] = r["id"]
            key = _norm(r["title"] or "")
            if len(key) >= 15:
                if key in by_title:
                    by_title[key] = None  # an ambiguous title cannot identify a seed
                else:
                    by_title[key] = r["id"]

        aliases = dbmod.unique_aliases(arxiv_ids)
        for p in unique.values():
            aid = p["arxiv_id"] or (p["id"] if p["source"] == "arxiv" else None)
            target = aid if aid in known else aliases.get(aid)
            saved = restored.get(p["id"])
            if p["id"] not in known and not saved:
                saved = restored.get(target)
            if saved:
                # Keep the original key so restored votes, seeds and digest history still refer to it.
                c.execute(
                    "UPDATE papers SET title=:title,authors=:authors,abstract=:abstract,published=:published,"
                    "added=:published,categories=:categories,url=:url,source=:source,journal=:journal,"
                    "doi=COALESCE(:doi,doi),arxiv_id=COALESCE(:arxiv_id,arxiv_id),embedding=NULL,hl=NULL "
                    "WHERE id=:saved AND added=''", {**p, "saved": saved})
                known[saved] = bool(p["abstract"])
                if aid and aid != saved:
                    aliases[aid] = saved
                    arxiv_ids[saved] = aid
                continue
            if p["id"] in known:
                # OpenAlex sometimes adds the preprint link after the journal paper was stored.
                if aid and not arxiv_ids[p["id"]] and not target:
                    c.execute("UPDATE papers SET arxiv_id=? WHERE id=?", (aid, p["id"]))
                    arxiv_ids[p["id"]] = aid
                    aliases[aid] = p["id"]
                # downloaded again (every Fetch, the weekly deep pass): take the abstract if it was missing,
                # since OpenAlex often adds it days after the paper itself
                if p["abstract"] and not known[p["id"]]:
                    c.execute("UPDATE papers SET abstract=?, embedding=NULL, hl=NULL WHERE id=?", (p["abstract"], p["id"]))
                    known[p["id"]] = True
                continue
            key = _norm(p["title"])
            if not target and len(key) >= 15:
                target = by_title.get(key)
                # If both already have IDs, a unique match would have been found above.
                if target and aid and arxiv_ids[target]:
                    target = None
            if target:  # same paper under another source: merge what is new
                c.execute(
                    "UPDATE papers SET journal=COALESCE(journal,?), doi=COALESCE(doi,?), "
                    "arxiv_id=COALESCE(arxiv_id,?) WHERE id=?",
                    (p["journal"], p["doi"], aid, target),
                )
                if aid and aid != target:
                    aliases[aid] = target
                    arxiv_ids[target] = aid
                if p["abstract"] and not known[target]:
                    c.execute("UPDATE papers SET abstract=?, embedding=NULL, hl=NULL WHERE id=?", (p["abstract"], target))
                    known[target] = True
                continue
            p["added"] = stamp if mark_new else p["published"]
            # Insert before processing the next paper so a same-batch merge updates a real row.
            c.execute(
                "INSERT INTO papers(id,title,authors,abstract,published,categories,url,source,journal,doi,arxiv_id,added) "
                "VALUES(:id,:title,:authors,:abstract,:published,:categories,:url,:source,:journal,:doi,:arxiv_id,:added)",
                p,
            )
            new += 1
            known[p["id"]] = bool(p["abstract"])
            arxiv_ids[p["id"]] = aid
            if aid and aid != p["id"]:
                aliases[aid] = p["id"]
            if len(key) >= 15:
                by_title[key] = None if key in by_title else p["id"]
    return new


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


def search_titles(model_name: str, max_minutes=None, should_stop=lambda: False, on_wait=None, progress=None) -> dict:
    """Search arXiv for the exact title of every journal paper still without an abstract, best match first,
    one request every 3 s (arXiv's rule), waiting when arXiv refuses. Each paper is searched at most twice,
    the second time only once it has been here for TITLE_RETRY_AFTER_DAYS days (an abstract that appears
    later); then it is left alone and ranked by its title. Only one search runs at a time (abstracts.lock).
    Returns {"searched", "found", "stopped"}."""
    out = {"searched": 0, "found": 0, "stopped": ""}
    with scheduler.abstracts_lock() as acquired:
        if not acquired:
            out["stopped"] = "another search is running"
            return out
        import arxiv
        import rank  # here, because rank imports this module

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
            text = journals.title_lookup(client, r["title"], on_wait=on_wait)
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


def embed_missing(model_name: str, progress=None, chunk: int = 64, *, local_only: bool = False) -> int:
    """Commit each batch separately so an interrupted recovery can resume."""
    with db() as c:
        rows = c.execute(
            "SELECT id, title, abstract FROM papers WHERE embedding IS NULL"
        ).fetchall()
        if not rows:
            return 0
        existing = c.execute(
            "SELECT length(embedding) FROM papers WHERE embedding IS NOT NULL LIMIT 1"
        ).fetchone()
    total = len(rows)
    saved = 0
    for start in range(0, total, chunk):
        part = rows[start : start + chunk]
        texts = [f"{r['title'] or ''}. {r['abstract'] or ''}" for r in part]
        vecs = embed.encode(texts, model_name, local_only=local_only)
        if existing and vecs[0].nbytes != existing[0]:
            raise ValueError("The ranking model does not match the stored vector size.")
        with db() as c:
            # A background search may have supplied an abstract while we encoded the title.
            saved += c.executemany(
                "UPDATE papers SET embedding=? WHERE id=? AND embedding IS NULL AND title IS ? AND abstract IS ?",
                [(v.tobytes(), r["id"], r["title"], r["abstract"]) for v, r in zip(vecs, part)],
            ).rowcount
        if progress:
            progress(min(start + chunk, total), total)
    return saved


def set_votes(ids: list[str], label: int) -> None:
    with db() as c:
        c.executemany(
            "INSERT INTO votes(paper_id,label) VALUES(?,?) "
            "ON CONFLICT(paper_id) DO UPDATE SET label=excluded.label, ts=CURRENT_TIMESTAMP",
            [(i, label) for i in ids],
        )


def cached_seeds(ids: list[str]) -> set[str]:
    """Requested IDs with a usable local record, including preprints stored under a journal ID."""
    with db() as c:
        aliases = dbmod.arxiv_aliases(c)
        return {pid for pid in ids if c.execute(
            "SELECT 1 FROM papers WHERE id=? AND embedding IS NOT NULL AND added IS NOT ''",
            (aliases.get(pid, pid),),
        ).fetchone()}


def add_seeds(ids: list[str]) -> int:
    with db() as c:
        aliases = dbmod.arxiv_aliases(c)
        return c.executemany("INSERT OR IGNORE INTO seeds(paper_id) SELECT id FROM papers WHERE id=?",
                             [(aliases.get(pid, pid),) for pid in ids]).rowcount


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
