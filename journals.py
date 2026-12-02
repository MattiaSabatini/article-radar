"""Journal papers via OpenAlex (free, https://openalex.org)."""
from __future__ import annotations

import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, timedelta

import fetch

API = "https://api.openalex.org"

# Used for journals in "quantum" mode: keep only papers whose title/abstract match.
# Deliberately generous, the ranking sorts out the borderline ones.
QUANTUM_QUERY = (
    '(quantum OR qubit OR qubits OR entanglement OR entangled OR photonic OR "single-photon" '
    'OR squeezed OR squeezing OR "key distribution" OR cryptography OR "random number" '
    'OR "Bell inequality" OR interferometer OR "quantum optics")'
)
SELECT = "id,doi,title,display_name,publication_date,authorships,abstract_inverted_index,locations,primary_location,type"
TYPES = "article|review|letter"
PAGE = 100  # OpenAlex allows at most 100 results per page

_MIN_GAP = 0.3  # seconds between OpenAlex requests (it also rejects more than 100 per second)
_MAX_WAIT = 90  # never sleep longer than this on a "too many requests" answer
_last_request = 0.0
_api_key = ""


class RateLimited(Exception):
    """OpenAlex's daily request budget is used up."""


def configure(api_key: str = "") -> None:
    """A free OpenAlex API key (openalex.org/settings/api) raises the daily budget 10x."""
    global _api_key
    _api_key = api_key.strip()


def has_key() -> bool:
    return bool(_api_key)


def budget() -> dict:
    """Today's OpenAlex request budget, with or without a key (the two cases differ in size only)."""
    info = {"key": has_key()}
    try:
        rl = _get(f"{API}/rate-limit").get("rate_limit", {})
    except Exception as e:
        return {**info, "error": f"{type(e).__name__}: {e}"}
    return {**info, "limit": rl.get("credits_limit"), "remaining": rl.get("credits_remaining"),
            "resets_in_hours": round((rl.get("resets_in_seconds") or 0) / 3600, 1)}


def _budget_message(e: urllib.error.HTTPError) -> str:
    try:
        hours = float(e.headers.get("X-RateLimit-Reset", e.headers.get("Retry-After", 0))) / 3600
    except (TypeError, ValueError):
        hours = 0
    when = f" It resets in about {hours:.1f} hours (midnight UTC)." if hours else ""
    tip = "" if _api_key else " A free API key (openalex.org/settings/api) gives 10 times the daily budget."
    return f"OpenAlex's daily request budget is used up.{when}{tip}"


def _get(url: str, contact: str = "") -> dict:
    global _last_request
    if contact:
        url += ("&" if "?" in url else "?") + "mailto=" + urllib.parse.quote(contact)
    if _api_key:
        url += ("&" if "?" in url else "?") + "api_key=" + urllib.parse.quote(_api_key)
    last = None
    for attempt in range(5):
        time.sleep(max(0.0, _last_request + _MIN_GAP - time.time()))
        _last_request = time.time()
        wait = 2 * (attempt + 1)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "article-radar/1.0"})
            return json.load(urllib.request.urlopen(req, timeout=60))
        except urllib.error.HTTPError as e:
            last = e
            if e.code not in (429, 500, 502, 503, 504):
                raise
            if e.code == 429:
                try:
                    told = float(e.headers.get("Retry-After") or e.headers.get("X-RateLimit-Reset") or 0)
                except (TypeError, ValueError):
                    told = 0
                if told > _MAX_WAIT:  # budget gone for hours: stop instead of hanging
                    raise RateLimited(_budget_message(e)) from e
                wait = max(wait, told)
        except urllib.error.URLError as e:
            last = e
        time.sleep(wait)
    raise last


def _abstract(inverted: dict | None) -> str:
    """OpenAlex ships abstracts as an inverted index {word: [positions]}."""
    if not inverted:
        return ""
    pos = {}
    for word, idxs in inverted.items():
        for i in idxs:
            pos[i] = word
    text = " ".join(pos[i] for i in sorted(pos))
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"^\s*abstract[:.\s]+", "", text, flags=re.I)
    return " ".join(text.split())


def _to_paper(w: dict, journal: str) -> dict | None:
    title = " ".join((w.get("title") or w.get("display_name") or "").split())
    if not title:
        return None
    doi = (w.get("doi") or "").replace("https://doi.org/", "").lower()
    pid = f"doi:{doi}" if doi else "oa:" + w["id"].rsplit("/", 1)[-1]

    arxiv_id = None
    for loc in w.get("locations") or []:
        url = loc.get("landing_page_url") or ""
        if "arxiv.org" in url:
            m = fetch.ID_RE.search(url)
            if m:
                arxiv_id = m.group(1)
                break

    primary = (w.get("primary_location") or {}).get("landing_page_url") or ""
    authors = [a["author"]["display_name"] for a in (w.get("authorships") or []) if a.get("author")]
    return {
        "id": pid,
        "title": title,
        "authors": ", ".join(authors[:20]) + (" et al." if len(authors) > 20 else ""),
        "abstract": _abstract(w.get("abstract_inverted_index")),
        "published": (w.get("publication_date") or "1970-01-01") + "T00:00:00+00:00",
        "categories": "",
        "url": f"https://doi.org/{doi}" if doi else primary,
        "source": "journal",
        "journal": journal,
        "doi": doi or None,
        "arxiv_id": arxiv_id,
    }


def fetch_journal(src: dict, since: str, max_results: int = 3000, contact: str = "") -> list[dict]:
    """New papers of one journal. src = {"name", "id", "mode": "all" | "quantum"}."""
    filters = [
        f"primary_location.source.id:{src['id']}",
        f"from_publication_date:{since}",
        f"type:{TYPES}",
    ]
    if src.get("mode") == "quantum":
        filters.append(f"title_and_abstract.search:{QUANTUM_QUERY}")
    base = (
        f"{API}/works?filter={urllib.parse.quote(','.join(filters), safe=':,|()')}"
        f"&select={SELECT}&per-page={PAGE}"
    )
    out, cursor = [], "*"
    while cursor and len(out) < max_results:
        data = _get(f"{base}&cursor={urllib.parse.quote(cursor)}", contact)
        for w in data.get("results", []):
            p = _to_paper(w, src["name"])
            if p:
                out.append(p)
        cursor = data.get("meta", {}).get("next_cursor")
        if not data.get("results"):
            break
    return out[:max_results]


# --- how far back to look for a journal ---------------------------------------------------------------
# OpenAlex creates the record of a paper some time after its publication date: usually within a day or two,
# but for some journals (those that date papers by issue, the 1st of the month) up to a month. A download
# that looks back too little never finds those papers. So each journal gets its own look-back, measured once
# from a random sample of its papers: the delay that covers 99% of them, plus a margin.
LAG_SAMPLE = 200        # papers sampled (one OpenAlex request)
LAG_MIN_PAPERS = 25     # fewer than this and the measure means nothing
LAG_FROM_DAYS = 270     # sample papers published between 270 and 40 days ago: recent, but old enough
LAG_TO_DAYS = 40        # for their (late) OpenAlex records to exist
LAG_MARGIN_DAYS = 1     # a daily fetch sees a new record up to a day after it was created
# No extra margin for holidays: tested on Christmas 2025, Easter and August, a longer window recovers nothing
# (the papers lost at Christmas are almost all dated 1 January and created months later; +28 days gives 98.1%
# instead of 97.3%), and Easter and August are caught 100% without it.
MIN_LOOKBACK = 5
MAX_LOOKBACK = 120
UNKNOWN_LOOKBACK = 30   # too few papers to measure: a long look-back is cheap for a journal that small


def lookback_from_lags(lags: list[int]) -> int:
    """Days to look back for a journal, given the delays (days between publication date and OpenAlex record)."""
    lags = sorted(max(0, n) for n in lags)
    p99 = lags[max(0, math.ceil(0.99 * len(lags)) - 1)]
    return max(MIN_LOOKBACK, min(MAX_LOOKBACK, p99 + LAG_MARGIN_DAYS))


def measure_lookback(journal_id: str, contact: str = "") -> dict:
    """{"days", "papers", "p99"}: the look-back of one journal, from a random sample of its papers."""
    today = date.today()
    filters = [
        f"primary_location.source.id:{journal_id}",
        f"from_publication_date:{(today - timedelta(days=LAG_FROM_DAYS)).isoformat()}",
        f"to_publication_date:{(today - timedelta(days=LAG_TO_DAYS)).isoformat()}",
        f"type:{TYPES}",
    ]
    url = (f"{API}/works?filter={urllib.parse.quote(','.join(filters), safe=':,|()')}"
           f"&sample={LAG_SAMPLE}&seed=7&per-page={LAG_SAMPLE}&select=publication_date,created_date")
    lags = []
    for w in _get(url, contact).get("results", []):
        try:
            lags.append((date.fromisoformat(w["created_date"][:10]) - date.fromisoformat(w["publication_date"])).days)
        except (KeyError, TypeError, ValueError):
            continue
    if len(lags) < LAG_MIN_PAPERS:
        return {"days": UNKNOWN_LOOKBACK, "papers": len(lags), "p99": None}
    days = lookback_from_lags(lags)
    return {"days": days, "papers": len(lags), "p99": days - LAG_MARGIN_DAYS}


def _s2_batch(dois: list[str]) -> list | None:
    """Semantic Scholar abstracts for many DOIs in one request. None if the service failed."""
    body = json.dumps({"ids": [f"DOI:{d}" for d in dois]}).encode()
    for attempt in range(3):
        try:
            req = urllib.request.Request(
                "https://api.semanticscholar.org/graph/v1/paper/batch?fields=abstract",
                data=body, headers={"Content-Type": "application/json", "User-Agent": "article-radar/1.0"},
            )
            return json.load(urllib.request.urlopen(req, timeout=60))
        except (urllib.error.URLError, TimeoutError):
            time.sleep(3 * (attempt + 1))
    return None


def lookup_abstracts(rows: list, title_limit: int = 40, progress=None) -> tuple[dict, set]:
    """Find missing abstracts. rows have id, title, doi, arxiv_id (newest first).

    Order: arXiv id given by OpenAlex, then Semantic Scholar (bulk), then an exact-title
    search on arXiv (3 s per request, so capped per run).
    Returns ({id: abstract}, ids that went through every step and count as one failed attempt).
    """
    found: dict[str, str] = {}
    tried: set[str] = set()

    # a) arXiv id known
    by_arxiv = {r["arxiv_id"]: r["id"] for r in rows if r["arxiv_id"]}
    ids = list(by_arxiv)
    for i in range(0, len(ids), 50):
        try:
            got = fetch.by_ids(ids[i : i + 50])
        except fetch.ArxivIncomplete as e:  # arXiv refusing: keep what arrived, the rest is tried next time
            got = e.partial
        for r in got:
            if r["abstract"] and r["id"] in by_arxiv:
                found[by_arxiv[r["id"]]] = r["abstract"]

    # b) Semantic Scholar, in bulk
    todo = [r for r in rows if r["id"] not in found and r["doi"]]
    for i in range(0, len(todo), 400):
        chunk = todo[i : i + 400]
        res = _s2_batch([r["doi"] for r in chunk])
        if res is None:
            continue  # service down: skip, it will be retried next run
        for r, d in zip(chunk, res):
            if d and d.get("abstract"):
                found[r["id"]] = " ".join(d["abstract"].split())

    # c) exact title on arXiv (slow, capped)
    import arxiv

    client = arxiv.Client(delay_seconds=3, num_retries=2)
    todo = [r for r in rows if r["id"] not in found][:title_limit]
    norm = lambda t: re.sub(r"\W+", "", t.lower())
    for n, r in enumerate(todo, 1):
        if fetch.denied_until():  # arXiv denied access (HTTP 403): no more requests, the rest waits for next run
            break
        q = 'ti:"' + re.sub(r"[^A-Za-z0-9 ]+", " ", r["title"]) + '"'
        try:
            hit = next(iter(client.results(arxiv.Search(query=q, max_results=1))), None)
        except Exception as e:
            if fetch.is_denied(e):
                fetch.mark_denied()
                break
            hit = None
        if hit and norm(hit.title) == norm(r["title"]):
            found[r["id"]] = " ".join(hit.summary.split())
        tried.add(r["id"])
        if progress:
            progress(n, len(todo))
    # rows beyond the cap were not searched on arXiv: they get another chance next run
    return found, tried


TITLE_WAITS = (30, 60, 120, 300, 600)  # seconds to wait after a refusal from arXiv, longer each time


def title_lookup(client, title: str, waits=TITLE_WAITS, on_wait=None) -> str | None:
    """The abstract of the arXiv paper with exactly this title: the text, "" if there is none,
    None if arXiv kept refusing (rate limit, server down), so that the attempt is not counted."""
    import arxiv

    q = 'ti:"' + re.sub(r"[^A-Za-z0-9 ]+", " ", title or "") + '"'
    norm = lambda t: re.sub(r"\W+", "", (t or "").lower())
    for wait in tuple(waits) + (None,):
        if fetch.denied_until():  # arXiv denied access recently (HTTP 403): send nothing
            return None
        try:
            hit = next(iter(client.results(arxiv.Search(query=q, max_results=1))), None)
            return " ".join(hit.summary.split()) if hit and norm(hit.title) == norm(title) else ""
        except Exception as e:
            if fetch.is_denied(e):  # a 403 is never retried
                fetch.mark_denied()
                return None
            if wait is None:
                return None
            if on_wait:
                on_wait(wait)
            time.sleep(wait)


def discover(query: str, contact: str = "", years: int = 2, limit: int = 120) -> list[dict]:
    """Journals that published the most papers on a topic recently (any topic word or phrase)."""
    q = query.replace('"', " ").replace(",", " ").strip()
    if " " in q:
        q = f'"{q}"'
    since = (date.today() - timedelta(days=365 * years)).isoformat()
    filt = (f"primary_location.source.type:journal,from_publication_date:{since},"
            f"type:{TYPES},title_and_abstract.search:{q}")
    url = (f"{API}/works?filter={urllib.parse.quote(filt, safe=':,|()')}"
           "&group_by=primary_location.source.id&per-page=200")
    return [
        {"name": g["key_display_name"], "id": g["key"].rsplit("/", 1)[-1], "papers": g["count"]}
        for g in _get(url, contact).get("group_by", [])
        if "openalex.org/S" in (g.get("key") or "")
    ][:limit]


def resolve(ref: str, contact: str = "") -> dict | None:
    """Turn what you typed into {"name", "id"}: an OpenAlex id, an ISSN or a journal name."""
    ref = ref.strip()
    fields = "id,display_name"
    try:
        if re.fullmatch(r"S\d+", ref):
            s = _get(f"{API}/sources/{ref}?select={fields}", contact)
        elif re.fullmatch(r"\d{4}-\d{3}[\dXx]", ref):
            s = _get(f"{API}/sources/issn:{ref.upper()}?select={fields}", contact)
        else:
            hits = search_sources(ref, contact)
            return {"name": hits[0]["name"], "id": hits[0]["id"]} if hits else None
        return {"name": s["display_name"], "id": s["id"].rsplit("/", 1)[-1]}
    except urllib.error.HTTPError:
        return None


def search_sources(query: str, contact: str = "") -> list[dict]:
    """Find journals by name, for the 'add journal' box."""
    url = f"{API}/sources?search={urllib.parse.quote(query)}&filter=type:journal&per-page=8&select=id,display_name,issn_l,works_count"
    return [
        {"name": s["display_name"], "id": s["id"].rsplit("/", 1)[-1], "issn": s.get("issn_l"), "works": s["works_count"]}
        for s in _get(url, contact).get("results", [])
    ]
