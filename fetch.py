"""Download metadata from arXiv."""
from __future__ import annotations

import re
import time
from datetime import date, datetime, timedelta, timezone

import arxiv

_VERSION = re.compile(r"v\d+$")
ID_RE = re.compile(r"(\d{4}\.\d{4,5}|[a-z\-]+(?:\.[A-Z]{2})?/\d{7})")


def _to_dict(r: arxiv.Result) -> dict:
    pid = _VERSION.sub("", r.entry_id.split("/abs/")[-1])
    return {
        "id": pid,
        "title": " ".join(r.title.split()),
        "authors": ", ".join(a.name for a in r.authors),
        "abstract": " ".join(r.summary.split()),
        "published": r.published.astimezone(timezone.utc).isoformat(),
        "categories": " ".join(r.categories),
        "url": r.entry_id,
    }


def _client() -> arxiv.Client:
    # big pages: a week of quant-ph is ~700 papers, so 2 requests instead of 8 (arXiv asks for 1 request per 3 s).
    # One quick retry only: while arXiv is refusing (429) every extra request makes the block last longer,
    # so the real waiting is done by _gather, with longer and longer pauses.
    return arxiv.Client(page_size=500, delay_seconds=3, num_retries=1)


class ArxivIncomplete(Exception):
    """arXiv kept refusing (rate limit, server error). `partial` holds the papers downloaded before that."""

    def __init__(self, partial: list[dict], error: Exception):
        super().__init__(f"{type(error).__name__}: {error}")
        self.partial, self.error = partial, error


# seconds to wait before each new attempt after an HTTP 429 (too many requests) or a server error
RETRY_WAITS = (20, 60, 120, 240)
_RETRYABLE = (429, 500, 502, 503, 504)


def _gather(search: arxiv.Search, cutoff: datetime | None = None, on_wait=None) -> list[dict]:
    """Every result of the search (newest first), stopping at `cutoff` if given.

    The library only retries a few seconds apart, which is not enough after a 429, so this waits longer
    and carries on from the paper where it stopped (no paper is downloaded twice). If arXiv keeps refusing,
    ArxivIncomplete carries what was downloaded, so that it is not thrown away.
    """
    out: list[dict] = []
    attempt = 0
    while True:
        try:
            for r in _client().results(search, offset=len(out)):
                if cutoff and r.published < cutoff:
                    return out
                out.append(_to_dict(r))
            return out
        except (arxiv.HTTPError, arxiv.UnexpectedEmptyPageError) as e:
            if isinstance(e, arxiv.HTTPError) and e.status not in _RETRYABLE:
                raise
            if attempt >= len(RETRY_WAITS):
                raise ArxivIncomplete(out, e) from e
            wait = RETRY_WAITS[attempt]
            attempt += 1
            if on_wait:
                on_wait(wait)
            time.sleep(wait)


def recent(categories: list[str], days: int, max_results: int | None = None, on_wait=None) -> list[dict]:
    """Papers in the given categories submitted within the last `days` days (all of them, unless max_results is set)."""
    query = " OR ".join(f"cat:{c}" for c in categories)
    search = arxiv.Search(
        query=query, max_results=max_results, sort_by=arxiv.SortCriterion.SubmittedDate
    )
    return _gather(search, datetime.now(timezone.utc) - timedelta(days=days), on_wait)


def between(categories: list[str], start: date, end: date, max_results: int = 3000) -> list[dict]:
    """Papers in the given categories submitted from `start` to `end` (both days included)."""
    cats = " OR ".join(f"cat:{c}" for c in categories)
    query = f"({cats}) AND submittedDate:[{start:%Y%m%d}0000 TO {end:%Y%m%d}2359]"
    search = arxiv.Search(
        query=query, max_results=max_results, sort_by=arxiv.SortCriterion.SubmittedDate
    )
    return _gather(search)


def by_ids(ids: list[str], on_wait=None) -> list[dict]:
    """The arXiv papers with these ids. Like every download here it waits and goes on when arXiv refuses
    (429/503); if arXiv keeps refusing, ArxivIncomplete carries the papers downloaded so far."""
    if not ids:
        return []
    return _gather(arxiv.Search(id_list=ids), on_wait=on_wait)


def parse_ids(text: str) -> list[str]:
    """Extract arXiv IDs from free text (bare IDs or URLs)."""
    seen, out = set(), []
    for m in ID_RE.findall(text):
        if m not in seen:
            seen.add(m)
            out.append(m)
    return out
