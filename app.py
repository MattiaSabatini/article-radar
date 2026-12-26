"""Article Radar: local server with a web interface. Start with: python app.py"""
import csv
import json
import os
import re
import socket
import sqlite3
import sys
import threading
import time
import uuid
import webbrowser
from collections import OrderedDict
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import quote, urlsplit

from flask import Flask, Response, jsonify, render_template, request

import config_file
import csv_export
import db
import digest
import embed
import feedback
import highlight
import fetch
import journallist
import journals
import local_backup
import phone
import pipeline
import radar_server
import rank
import scheduler
import settings_sync
import task_permissions
import shortcut
import source_merge
import tray

HERE = Path(__file__).parent
CONFIG_PATH = HERE / "config.json"
DEFAULT_JOURNALS = json.loads((HERE / "default_journals.json").read_text(encoding="utf-8"))
DEFAULT_CONFIG = {
    # the defaults are the settings the author uses every day: quant-ph, checked daily at noon, a short digest
    "categories": ["quant-ph"],
    "days_back": 1,
    "model": "BAAI/bge-small-en-v1.5",
    "journals_days_back": 1,    # general look-back for journal papers (each journal also has its own, in journals.csv)
    "max_per_journal": 2000,    # safety cap per journal and per run
    "contact_email": "",        # optional: lets OpenAlex put you in its faster "polite" pool
    "openalex_api_key": "",     # optional and free (openalex.org/settings/api): 10x the daily budget
    "auto_fetch_time": "12:00",   # time of the daily automatic fetch (HH:MM), run by the scheduled task (Windows Task Scheduler or cron)
    "new_days": 1,                # a paper stays in New this many days after it reached the radar, then waits in Unvoted
    "hide_below_score": 5,        # papers you have not voted on, with a score below this, skip New and wait in Unvoted (0-100)
    "fetch_on_start": True,       # run Fetch new by itself every time the app starts
    "quit_on_close": True,        # quit the app (and so close the run.bat window) when the browser page is closed
    "setup_done": False,          # the welcome page of the first start was confirmed (see /api/setup)
    # digest of the best new papers, sent right after the daily automatic fetch (see digest.py);
    # on by default, it starts as soon as an email or a Telegram chat is set up
    "digest_enabled": True,
    "digest_every_days": 1,       # one digest every N days
    "digest_top_n": 5,            # up to N papers (4 by match + 1 by similarity with the default size)
    "digest_min_score": 0,        # ...and only those with a match of at least this (0-100); 0 = no minimum
    "email_enabled": True, "telegram_enabled": True,  # a channel can be switched off and keep its settings
    "email_to": "",
    "smtp_host": "", "smtp_port": 587, "smtp_security": "starttls",  # starttls (587), ssl (465) or none
    "smtp_user": "", "smtp_password": "",
    "telegram_token": "", "telegram_chat_id": "",
}
PAGE_SIZE = 200
MAX_SNAPSHOTS = 8  # recent open lists across browser tabs and devices
_snapshots = OrderedDict()
_snapshots_lock = threading.Lock()

app = Flask(__name__)
status = {"running": False, "message": "", "error": None, "progress": None, "step": ""}
status_lock = threading.Lock()
DOWNLOAD_BUSY = "Another download is running. Please try again when it finishes."


def load_config(*, create=True) -> dict:
    with config_file.lock:
        if CONFIG_PATH.exists():
            cfg = {**DEFAULT_CONFIG, **config_file.read(CONFIG_PATH)}
        else:
            cfg = DEFAULT_CONFIG.copy()
            if create:
                save_config(cfg)
    journals.configure(cfg["openalex_api_key"])
    return cfg


def save_config(cfg: dict, journal_rows=None, *, original=None):
    if journal_rows is None:
        config_file.write(CONFIG_PATH, cfg)
        return None
    with journallist.editing():
        rows = journallist.decode(journallist.encode(journal_rows))
        if original is not None:
            base = journallist.decode(journallist.encode(original))
            latest = journallist.read() if journallist.FILE.exists() else []
            rows = source_merge.merge(base, rows, latest, field="id")
        config_file.write(CONFIG_PATH, cfg, (journallist.FILE, journallist.encode(rows)))
    return rows


def get_journals() -> list[dict]:
    """The journal list lives in data/journals.csv (hand-editable), not in config.json."""
    # first run: use journals saved by an earlier version in config.json, else the defaults
    with config_file.lock:
        old = None
        if not journallist.FILE.exists() and CONFIG_PATH.exists():
            old = config_file.read(CONFIG_PATH).get("journals")
        return journallist.load(old or DEFAULT_JOURNALS)


def settings_error():
    return jsonify(error="Could not save settings. Close any open settings or journal files, "
                         "check write access and disk space, then try again."), 500


def say(msg: str) -> None:
    status["message"] = msg


class NoSourcesAvailable(RuntimeError):
    """No complete source check. Keep the last successful run available for catch-up."""


def _reserve_download(lease: ExitStack) -> bool:
    """Reserve the download before changing any settings or accepting a job."""
    with status_lock:
        if status["running"]:
            return False
        try:
            if not lease.enter_context(scheduler.download_lock()):
                status.update(error=None, message=DOWNLOAD_BUSY, progress=None, step="")
                return False
        except OSError as exc:
            status.update(error=f"Cannot lock the download ({type(exc).__name__}). Check the data folder.",
                          message="", progress=None, step="")
            return False
        return True


def start_job(fn, *, reservation=None) -> bool:
    """Transfer the open lock to the worker without leaving a gap after setup or backfill settings."""
    if reservation is None:
        with ExitStack() as pending:
            if not _reserve_download(pending):
                return False
            lease = pending.pop_all()
    else:
        lease = reservation.pop_all()
    with status_lock:
        status.update(running=True, error=None, message="Starting…", progress=None, step="", recovered_papers=0)

    def runner():
        try:
            with lease:
                fn()
        except NoSourcesAvailable as e:
            status["error"] = str(e)
        except Exception as e:  # shown in the UI
            status["error"] = f"{type(e).__name__}: {e}"
        finally:
            with status_lock:
                status.update(running=False, progress=None, step="")

    try:
        threading.Thread(target=runner, daemon=True).start()
    except BaseException:
        lease.close()
        with status_lock:
            status.update(running=False, message="", error="Could not start the download. Please try again.")
        raise
    return True


def download_error():
    error = status.get("error")
    return jsonify(started=False, error=error or DOWNLOAD_BUSY), 500 if error else 409


def embed_progress(d: int, t: int) -> None:
    say(f"Embedding {d}/{t}")
    step("Embeddings", d, t)


# The progress bar of Fetch new: each step gets a share of the bar, roughly its share of the time.
UPDATE_STEPS = (("Journals", 0.45), ("arXiv", 0.20), ("Missing abstracts", 0.05), ("Embeddings", 0.30))


def step(name: str, done: int = 0, total: int = 0) -> None:
    """Move the bar: `done` of `total` inside step `name`. Nothing happens outside Fetch new (no bar then)."""
    names = [n for n, _ in UPDATE_STEPS]
    if status.get("progress") is None or name not in names:
        return
    k = names.index(name)
    part = min(done, total) / total if total else 0.0
    value = sum(w for _, w in UPDATE_STEPS[:k]) + UPDATE_STEPS[k][1] * part
    # Finishing the last batch can still leave state to save before the worker exits.
    status.update(progress=max(value, status["progress"]), step=f"Step {k + 1} of {len(UPDATE_STEPS)}: {name}")


def ensure_lookbacks(all_journals: list, contact: str = "") -> bool:
    """Give every enabled journal that has no "days" its own look-back, measured on OpenAlex (journals.measure_lookback).

    This is what happens when a journal is added: the next download measures it first, writes the number in
    journals.csv (clear the cell to measure again) and uses it at once. Returns True if the list changed.
    """
    todo = [j for j in all_journals if j["enabled"] and journallist.is_resolved(j["id"]) and not j.get("days")]
    changed = False
    for k, j in enumerate(todo, 1):
        say(f"Measuring how late OpenAlex adds the papers of {j['name']} ({k}/{len(todo)})…")
        try:
            j["days"] = journals.measure_lookback(j["id"], contact)["days"]
            changed = True
        except journals.RateLimited:
            break  # budget used up: the general minimum applies, the next download tries again
        except Exception:
            continue  # this journal could not be measured now; the general minimum applies
    return changed


def fetch_journal_papers(cfg: dict, days: int, mark_new: bool = True, extra: int = 0) -> tuple[int, list, int]:
    """Return new papers, problems and the number of journal checks that completed.

    `days` is the general look-back; a journal with its own "days" in journals.csv looks back at least that
    far, plus `extra` days (the days missed since the last download that worked).
    """
    original = get_journals()
    all_journals = [row.copy() for row in original]
    new, failed, checked = 0, [], 0
    # rows added by hand with only a name (or an ISSN): look up their OpenAlex id once
    changed = False
    for j in all_journals:
        if j["enabled"] and not journallist.is_resolved(j["id"]):
            say(f"Looking up journal: {j['name']}…")
            try:
                found = journals.resolve(j["id"] or j["name"], cfg["contact_email"])
            except journals.RateLimited as e:
                failed.append(f"stopped at {j['name']}: {e}")
                return new, failed, checked
            except (OSError, ValueError) as e:
                failed.append(f"{j['name']} ({type(e).__name__})")
                continue
            if found:
                j["name"], j["id"], changed = found["name"], found["id"], True
            else:
                failed.append(f"{j['name']} (not found)")
    if ensure_lookbacks(all_journals, cfg["contact_email"]) or changed:
        try:
            journallist.save_lookups(original, all_journals)
        except (PermissionError, FileNotFoundError, UnicodeDecodeError, csv.Error):
            pass  # The file may be open in Excel or being edited. Retry on the next download.
    enabled = [j for j in all_journals if j["enabled"] and journallist.is_resolved(j["id"])]
    for k, src in enumerate(enabled, 1):
        say(f"Journals {k}/{len(enabled)}: {src['name']}…")
        step("Journals", k - 1, len(enabled))
        since = (date.today() - timedelta(days=max(days, (src.get("days") or 0) + extra))).isoformat()
        try:
            new += pipeline.save_papers(
                journals.fetch_journal(src, since, cfg["max_per_journal"], cfg["contact_email"]), mark_new
            )
            checked += 1  # Empty responses and papers already stored still count.
        except journals.RateLimited as e:  # no point in trying the other journals
            failed.append(f"stopped at {src['name']}: {e}")
            break
        except Exception as e:
            failed.append(f"{src['name']} ({type(e).__name__})")
    step("Journals", 1, 1)
    return new, failed, checked


ARXIV_WINDOW_DAYS = 7      # backfill asks arXiv one week at a time: an error loses one week, not everything
ARXIV_WINDOW_CAP = 3000    # papers per window; if reached, the week is reported as truncated


def fetch_arxiv_range(cfg: dict, days: int) -> tuple[int, list]:
    """Download the arXiv papers of your categories for the last `days` days, newest week first."""
    end = date.today()
    windows, start = [], end - timedelta(days=days)
    while start <= end:
        windows.append((start, min(start + timedelta(days=ARXIV_WINDOW_DAYS - 1), end)))
        start += timedelta(days=ARXIV_WINDOW_DAYS)
    new, failed = 0, []
    for k, (a, b) in enumerate(reversed(windows), 1):
        say(f"arXiv {k}/{len(windows)}: {a} to {b}…")
        try:
            papers = fetch.between(cfg["categories"], a, b, ARXIV_WINDOW_CAP)
        except fetch.ArxivIncomplete as e:  # keep the part that arrived
            new += pipeline.save_papers(e.partial, mark_new=False)
            failed.append(f"arXiv {a} to {b}: arXiv refused more requests, {len(e.partial)} papers saved, the week is incomplete")
            continue
        except Exception as e:
            failed.append(f"arXiv {a} to {b} ({type(e).__name__})")
            continue
        new += pipeline.save_papers(papers, mark_new=False)   # a backfill goes to the archive, not to New
        if len(papers) >= ARXIV_WINDOW_CAP:
            failed.append(f"arXiv {a} to {b}: more than {ARXIV_WINDOW_CAP} papers, the week is incomplete")
    return new, failed


def finish_papers(cfg: dict) -> int:
    """Look for missing abstracts, then compute all missing embeddings."""
    say("Looking for missing abstracts…")
    step("Missing abstracts")
    found = pipeline.complete_abstracts()  # the fast way; the slow title search on arXiv runs in the background
    say("Computing embeddings (the first run also downloads the model)…")
    step("Embeddings")
    pipeline.embed_missing(cfg["model"], embed_progress)
    return found


def summary(prefix: str, n_arxiv: int, n_journal: int, found: int, failed: list) -> str:
    msg = f"{prefix}: {n_arxiv} new arXiv papers, {n_journal} new journal papers, {found} abstracts recovered"
    return msg + (f". Problems: {', '.join(failed)}" if failed else "")


# arXiv shows a paper only when it announces it: a day after it was submitted, and up to three days
# after for submissions at the end of the week. The download looks back at least this many days (a
# margin over those 3), whatever "days_back" says, or the papers submitted in the hours before
# an announcement are missed. Papers already stored are skipped, so the extra days cost only seconds.
FETCH_MIN_DAYS = 5
# OpenAlex adds a journal paper between half a day and a day and a half after its publication date (no
# growth in the counts of the last 14 days over 14 hours; no record created more than 1 day late), so a daily
# fetch that looks back 1 day misses most of them (on 7-14 October it stored 24%). The download looks back
# at least this many days, whatever "journals_days_back" (the New tab) says.
JOURNAL_MIN_DAYS = 5


# --- fast every day, deep once a week, and catching up after a gap ------------------------------------
# The daily download is short (each source's own look-back). Once a week the automatic task looks much further
# back, to pick up what OpenAlex added very late (papers dated 1 January, or added months later) and anything an
# arXiv outage left behind. And when a download fails or does not run, the next one adds the days that were missed.
DEEP_EVERY_DAYS = 7          # the automatic task does a deep pass once a week
DEEP_JOURNAL_DAYS = 200      # every journal at least this far back (about 300 OpenAlex requests, 3-5 minutes)
DEEP_ARXIV_DAYS = 14         # arXiv at least this far back
DEEP_MANUAL_AFTER_DAYS = 14  # a Fetch new pressed by hand does it only if the automatic one has not for this long
MAX_GAP_DAYS = 60            # after a longer break, catching up is a job for Backfill


def _download_state_file():
    return db.DB_PATH.parent / "download_state.json"


def load_download_state() -> dict:
    """{"arxiv_ok", "journals_ok", "deep"}: dates of the last download that worked, and of the last deep pass."""
    try:
        return json.loads(_download_state_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def save_download_state(state: dict) -> None:
    _download_state_file().parent.mkdir(exist_ok=True)
    _download_state_file().write_text(json.dumps(state), encoding="utf-8")


def plan_update(state: dict, today: date, automatic: bool) -> dict:
    """How far back this download looks: {"gap_arxiv", "gap_journals", "deep"}."""
    def since(key):
        try:
            return (today - date.fromisoformat(state[key])).days
        except (KeyError, TypeError, ValueError):
            return None
    gap = lambda key: 0 if since(key) is None else max(0, min(MAX_GAP_DAYS, since(key) - 1))
    last_deep = since("deep")
    if automatic:
        deep = last_deep is None or last_deep >= DEEP_EVERY_DAYS
    else:  # keep the button fast; the automatic task does the deep pass
        deep = last_deep is not None and last_deep >= DEEP_MANUAL_AFTER_DAYS
    return {"gap_arxiv": gap("arxiv_ok"), "gap_journals": gap("journals_ok"), "deep": deep}


def job_update(automatic: bool = False) -> bool:
    """Synchronous entry point for scripts running a fetch directly."""
    with scheduler.download_lock() as acquired:
        if not acquired:
            say("Another download is running. Skipped this fetch.")
            return False
        run_update_locked(automatic)
        return True


def run_update_locked(automatic: bool = False) -> None:
    """The caller holds the lock for the entire job, including any completion records."""
    _job_update(automatic)
    if not automatic:  # in the app: look for the missing abstracts on arXiv while you use it
        start_title_search(load_config())
        start_highlights(load_config())


title_search = {"running": False, "message": ""}


def start_highlights(cfg: dict) -> bool:
    """Choose the key sentence of the new abstracts in the background; it waits while a download runs."""
    model = cfg.get("model") or load_config()["model"]
    return highlight.start(model, should_pause=lambda: bool(status.get("running")))


def start_title_search(cfg: dict) -> bool:
    """Search arXiv for the titles of the papers still without an abstract, in a background thread."""
    if title_search["running"]:
        return False
    title_search.update(running=True, message="Looking for missing abstracts on arXiv in the background…")

    def run():
        try:
            r = pipeline.search_titles(
                cfg["model"],
                progress=lambda d, t: title_search.update(message=f"Missing abstracts, arXiv title search in the background: {d}/{t}"))
            title_search["message"] = f"Background abstract search: {r['found']} found, {r['searched']} searched" + (
                f" ({r['stopped']})" if r["stopped"] else "")
        except Exception as e:
            title_search["message"] = f"Background abstract search failed: {type(e).__name__}: {e}"
        finally:
            title_search["running"] = False

    threading.Thread(target=run, daemon=True).start()
    return True


def _recover_embeddings(model: str) -> str:
    """Keep title-only restores and interrupted downloads usable without contacting other services."""
    say("Checking saved papers for missing scores…")
    step("Embeddings")

    def progress(done, total):
        say(f"Preparing saved papers for offline ranking ({done}/{total})…")
        step("Embeddings", done, total)

    try:
        count = pipeline.embed_missing(model, progress, local_only=True)
    except embed.LocalModelUnavailable as exc:
        return str(exc)
    except Exception as exc:
        return f"Offline ranking interrupted ({type(exc).__name__}). Retry Fetch new to resume."
    if count:
        status["recovered_papers"] = count
        return f"Restored offline ranking for {count} saved paper{'s' if count != 1 else ''}."
    return ""


def _job_update(automatic: bool) -> None:
    cfg = load_config()
    today = date.today()
    state = load_download_state()
    plan = plan_update(state, today, automatic)
    deep = plan["deep"]
    status.update(progress=0.0, step=f"Step 1 of {len(UPDATE_STEPS)}: Journals", recovered_papers=0)
    if deep:
        say(f"Weekly deep pass: every journal {DEEP_JOURNAL_DAYS} days back, arXiv {DEEP_ARXIV_DAYS} (a few minutes)…")
    # journals first: OpenAlex is reliable, while arXiv sometimes refuses requests for minutes (HTTP 429/503);
    # this way the journal papers are there even if arXiv makes you wait
    jdays = max(int(cfg["journals_days_back"]), JOURNAL_MIN_DAYS)
    n_journal, failed, journals_checked = fetch_journal_papers(
        cfg, max(jdays, DEEP_JOURNAL_DAYS) if deep else jdays, extra=plan["gap_journals"]
    )
    journals_ok = all(f.endswith("(not found)") for f in failed)
    say("Downloading papers from arXiv…")
    step("arXiv")
    days = max(int(cfg["days_back"]), FETCH_MIN_DAYS) + plan["gap_arxiv"]
    if deep:
        days = max(days, DEEP_ARXIV_DAYS)
    problems, arxiv_ok = [], True
    try:  # no limit on the number of papers: it stops at the date
        papers = fetch.recent(cfg["categories"], days, on_wait=lambda s: say(f"arXiv asked to slow down: waiting {s} s…"))
    except fetch.ArxivIncomplete as e:  # keep what was downloaded; the next fetch adds the missed days to its window
        papers, arxiv_ok = e.partial, False
        problems = [f"arXiv check incomplete ({e}), {len(papers)} papers received"]
    except OSError as e:
        papers, arxiv_ok = [], False
        problems = [f"arXiv unavailable ({type(e).__name__})"]
    n_arxiv = pipeline.save_papers(papers)
    step("arXiv", 1, 1)
    if not arxiv_ok and not journals_checked:
        # A local recovery is not a successful source check. Keep the retry dates and digest due.
        recovery = _recover_embeddings(cfg["model"])
        details = ", ".join(problems + failed)
        raise NoSourcesAvailable(" ".join(filter(None, ["No source completed its check.", recovery, details])))
    found = finish_papers(cfg)
    if arxiv_ok:
        state["arxiv_ok"] = today.isoformat()
    if journals_checked and journals_ok:
        state["journals_ok"] = today.isoformat()
    if deep and arxiv_ok and journals_ok:
        state["deep"] = today.isoformat()
    save_download_state(state)
    step("Embeddings", 1, 1)
    notes = (["weekly deep pass"] if deep else []) +         ([f"{max(plan['gap_arxiv'], plan['gap_journals'])} missed days caught up"] if plan["gap_arxiv"] or plan["gap_journals"] else [])
    say(summary("Done" + (f" ({', '.join(notes)})" if notes else ""), n_arxiv, n_journal, found, problems + failed))
    status["fetched_ok_at"] = datetime.now()  # a fetch that worked clears the red tray icon of an older failure


def job_backfill(months: int) -> None:
    """Older papers from both sources: arXiv (your categories) and the journals (OpenAlex)."""
    cfg = load_config()
    days = months * 31
    n_arxiv, failed_arxiv = fetch_arxiv_range(cfg, days)
    n_journal, failed_journals, _ = fetch_journal_papers(cfg, days, mark_new=False)
    found = finish_papers(cfg)
    say(summary(f"Backfill of {months} months done", n_arxiv, n_journal, found, failed_arxiv + failed_journals))


def job_seed(ids: list[str]) -> None:
    cached = pipeline.cached_seeds(ids)
    needed = [pid for pid in ids if pid not in cached]
    papers = []
    refused = ""
    if needed:
        say("Downloading seed papers…")
        try:
            papers = fetch.by_ids(needed, on_wait=lambda s: say(f"arXiv asked to slow down: waiting {s} s…"))
        except fetch.ArxivIncomplete as e:  # keep what arrived
            papers, refused = e.partial, str(e)
    if papers:
        pipeline.save_papers(papers)
        say("Computing embeddings…")
        pipeline.embed_missing(load_config()["model"], embed_progress)
    got = cached | {p["id"] for p in papers}
    added = pipeline.add_seeds([pid for pid in ids if pid in got])
    missing = [i for i in ids if i not in got]
    msg = f"Added {added} new seed{'s' if added != 1 else ''}. See the Seeds tab."
    if missing and refused:
        msg += f" arXiv refused to send the others for now, add them again later: {', '.join(missing)}"
    elif missing:
        msg += f" Not found on arXiv: {', '.join(missing)}"
    say(msg)


@app.route("/")
def index():
    return render_template("index.html")


# ---- the page as a phone app (installed from the browser, see README "On the phone") -------------

@app.route("/manifest.webmanifest")
def manifest():
    data = {"name": "Article Radar", "short_name": "Article Radar", "start_url": "/", "scope": "/",
            "display": "standalone", "background_color": "#f6f7f9", "theme_color": "#ef7d00",
            "icons": [{"src": "/static/icon-192.png", "sizes": "192x192", "type": "image/png"},
                      {"src": "/static/icon-512.png", "sizes": "512x512", "type": "image/png"}]}  # transparent icon: no "maskable" variant, the phone puts it on its own background
    return Response(json.dumps(data), mimetype="application/manifest+json")


SERVICE_WORKER = """
// Lets the phone install the page as an app. Nothing is cached: the radar always shows live data.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (e) => e.waitUntil(self.clients.claim()));
self.addEventListener("fetch", (e) => {
  if (e.request.mode !== "navigate") return;  // only page loads; data requests go straight to the network
  e.respondWith(fetch(e.request).catch(() => new Response(
    "<meta name=viewport content='width=device-width'><p style='font:16px system-ui;padding:24px'>"
    + "Article Radar is not reachable. Is the PC on, with Article Radar and Tailscale running?</p>",
    {headers: {"Content-Type": "text/html; charset=utf-8"}})));
});
"""


@app.route("/sw.js")
def service_worker():
    return Response(SERVICE_WORKER, mimetype="text/javascript", headers={"Cache-Control": "no-cache"})


@app.route("/api/desktop/status")
def desktop_status():
    """Settings > Desktop icon: is the shortcut on the desktop."""
    return jsonify(exists=shortcut.exists())


@app.route("/api/desktop", methods=["POST"])
def desktop_icon():
    try:
        where = shortcut.create()
    except Exception as e:
        return jsonify(error=str(e)), 500
    return jsonify(message=f"Icon added to the desktop ({where.name}).")


def rename_from_arxiv_radar() -> None:
    """Rename existing shortcuts. Keep the original Windows task and update it in place."""
    old_startup = phone.STARTUP_FILE.with_name(phone.OLD_STARTUP_NAME)
    if old_startup.exists():
        phone.install_autostart()
        old_startup.unlink(missing_ok=True)
    try:
        old_icon = shortcut.desktop() / shortcut.OLD_NAME
        if old_icon.exists():
            shortcut.create()
            old_icon.unlink(missing_ok=True)
    except Exception as e:
        print(f"Desktop icon not renamed: {e}", flush=True)


def needs_setup(cfg: dict) -> bool:
    """First start: the welcome page is shown until it is confirmed (an install that already has seeds or votes,
    from before this page existed, never sees it)."""
    if cfg.get("setup_done"):
        return False
    with db.db() as c:
        return not c.execute("SELECT EXISTS(SELECT 1 FROM seeds) OR EXISTS(SELECT 1 FROM votes)").fetchone()[0]


@app.route("/api/setup", methods=["POST"])
def setup():
    """The welcome page: the author's settings are filled in, you confirm or change them. Only here, with your
    yes, the app installs the daily task and puts the icon on the desktop; then it adds the seeds and fetches."""
    data = request.get_json(silent=True)
    try:
        changes = settings_changes(data, setup=True)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    ids = fetch.parse_ids(data.get("seeds", ""))
    with ExitStack() as reservation:
        if not _reserve_download(reservation):
            return download_error()
        return _finish_setup(data, changes, ids, reservation)


def _finish_setup(data, changes, ids, reservation):
    try:
        with config_file.lock:
            cfg = {**load_config(create=False), **changes}
            save_config(cfg)
    except (OSError, ValueError):
        return settings_error()
    notes = []
    schedule_error = None
    if data.get("daily"):
        try:
            if scheduler.task_installed() is not None:  # None: no scheduler on this system
                with task_permissions.interactive(direct_local_request()):
                    scheduler.install_task(cfg["auto_fetch_time"])
                notes.append(f"daily check at {cfg['auto_fetch_time']} installed")
        except Exception as e:
            schedule_error = f"Daily downloads were not scheduled. {e} Retry in Settings."
    if data.get("desktop"):
        try:
            shortcut.create()
            notes.append("icon added to the desktop")
        except Exception as e:
            notes.append(f"the desktop icon could not be made ({e})")

    def first_download():
        if ids:
            job_seed(ids)
        run_update_locked()

    start_job(first_download, reservation=reservation)
    return jsonify(started=True, message="; ".join(notes), schedule_error=schedule_error, seeds=len(ids))


@app.route("/api/phone/status")
def phone_status():
    """Settings > Phone: server mode (background + start at sign-in) and sharing through Tailscale."""
    return jsonify(server_mode=phone.autostart_installed(), running_as_server="--server" in sys.argv,
                   tailscale=phone.tailscale_status(), guide=phone.TAILSCALE_GUIDE, https_guide=phone.HTTPS_GUIDE)


@app.route("/api/phone", methods=["POST"])
def phone_action():
    action = request.get_json().get("action")
    try:
        if action == "server_on":
            phone.install_autostart()
            show_tray()  # this app now stays on as the server: the icon appears at once
            message = ("Server mode on: Article Radar keeps running in the background and starts when you sign in. "
                       "Closing this page no longer quits it.")
        elif action == "server_off":
            phone.remove_autostart()
            if "--server" not in sys.argv:
                tray.stop()  # opened from run.bat: it quits again with the page, so no icon
            message = "Server mode off: Article Radar no longer starts when you sign in, and it quits when you close the page."
        elif action in ("share_on", "share_off"):
            message = phone.share(action == "share_on")
        else:
            return jsonify(error="unknown action"), 400
    except Exception as e:
        return jsonify(error=str(e)), 500
    return jsonify(message=message)


@app.route("/api/info")
def info():
    with db.db() as c:
        c.execute("BEGIN")
        mode = rank.current_mode(c)
        # seeds are shown separately in the header, so "papers" counts only the others
        n = c.execute("SELECT COUNT(*) FROM papers WHERE id NOT IN (SELECT paper_id FROM seeds)").fetchone()[0]
        n_j = c.execute("SELECT COUNT(*) FROM papers WHERE journal IS NOT NULL").fetchone()[0]
        pos = c.execute("SELECT COUNT(*) FROM votes WHERE label=1").fetchone()[0]
        neg = c.execute("SELECT COUNT(*) FROM votes WHERE label=-1").fetchone()[0]
        seeds = c.execute("SELECT COUNT(*) FROM seeds").fetchone()[0]
        names = [r[0] for r in c.execute("SELECT DISTINCT journal FROM papers WHERE journal IS NOT NULL ORDER BY journal")]
    try:
        with config_file.lock:
            cfg, journal_rows = load_config(), get_journals()
    except (OSError, ValueError, csv.Error):
        return jsonify(error="Cannot read config.json or journals.csv. Check the files and reload the page."), 500
    return jsonify(papers=n, journal_papers=n_j, liked=pos, disliked=neg, seeds=seeds, mode=mode,
                   setup=needs_setup(cfg), config=cfg, journal_names=names, journals=journal_rows,
                   journals_file=str(journallist.FILE))


COLS = ("p.id,p.title,p.authors,p.abstract,p.published,p.categories,p.url,p.journal,p.source,p.doi,p.arxiv_id,p.hl,"
        "EXISTS(SELECT 1 FROM bookmarks b WHERE b.paper_id=p.id) AS saved")
JOINS = "LEFT JOIN votes v ON v.paper_id=p.id LEFT JOIN seeds s ON s.paper_id=p.id"


def version_links(paper):
    """Offer two destinations only when the archive identifies both versions."""
    # A paper imported from arXiv first can have its preprint ID only in the primary key.
    aid = paper["arxiv_id"] or (paper["id"] if paper["source"] == "arxiv" else "")
    if not fetch.ID_RE.fullmatch(aid):
        return None
    doi = (paper["doi"] or "").strip()
    if doi:
        if not re.fullmatch(r"10\.\d{4,9}/\S+", doi) or doi.lower().startswith("10.48550/arxiv."):
            return None
        journal = "https://doi.org/" + quote(doi)
    elif paper["source"] == "journal" and paper["url"]:
        # OpenAlex sometimes provides a publisher landing page without a DOI.
        journal = paper["url"]
        try:
            target = urlsplit(journal)
            host = (target.hostname or "").lower().rstrip(".")
        except ValueError:
            return None
        if target.scheme not in ("http", "https") or not host or host == "arxiv.org" or host.endswith(".arxiv.org"):
            return None
    else:
        return None
    return {"arxiv": "https://arxiv.org/abs/" + aid, "journal": journal}


def pack(rows, scores: dict) -> list[dict]:
    out = []
    for r in rows:
        d = dict(r)
        d["versions"] = version_links(r)
        d["saved"] = bool(d["saved"])
        d["has_abstract"] = bool(d["abstract"])
        d["hl"] = highlight.span(d.pop("hl", None)) if d["abstract"] else None  # [start, end] of the key sentence
        d["score"] = round(scores.get(d["id"], 0.0), 1)
        out.append(d)
    return out


def source_condition(journal: str) -> tuple[str, list]:
    """SQL for the 'All sources' dropdown: '' = everything, '__arxiv__' = no journal, else one journal."""
    if journal == "__arxiv__":
        return " AND p.journal IS NULL", []
    if journal:
        return " AND p.journal = ?", [journal]
    return "", []


SORTS = ("date", "date_asc", "score", "score_asc")
PUBLICATION_SORTS = {"published": "DESC", "published_asc": "ASC"}
VOTE_LABELS = {"liked": 1, "disliked": -1}


def history_order(view: str, sort: str) -> str:
    """Order votes or saves, keeping their usual order for equal publication times."""
    recent = "b.rowid DESC" if view == "saved" else "v.ts DESC, v.rowid ASC"
    if sort in PUBLICATION_SORTS:
        # Undated papers come last in both directions. Only use the fixed SQL keywords above.
        published = "COALESCE(p.published, '')"
        return f" ORDER BY {published} = '', {published} {PUBLICATION_SORTS[sort]}, {recent}"
    return " ORDER BY " + recent


def arrange(items: list, sort: str, score_of) -> list:
    """Order a tab's list. `items` arrive in the tab's own newest-first order; ties keep that order."""
    if sort == "score":
        items.sort(key=score_of, reverse=True)
    elif sort == "score_asc":
        items.sort(key=score_of)
    elif sort == "date_asc":
        items.reverse()
    return items


def page_rows(c, page, *, with_votes=False, view=None):
    """Fetch full records only for the selected IDs, in the requested order."""
    if not page:
        return []
    marks = ",".join("?" * len(page))
    fields = COLS + (", v.label AS vote, (s.paper_id IS NOT NULL) AS seed" if with_votes else "")
    joins = JOINS if with_votes else ""
    condition = ""
    if view in ("new", "unvoted"):
        fields += ", p.added, p.later"
        joins = JOINS
        condition = " AND v.paper_id IS NULL AND s.paper_id IS NULL AND p.embedding IS NOT NULL"
        if view == "new":
            condition += " AND p.later IS NULL"
    elif view == "saved":
        condition = " AND EXISTS(SELECT 1 FROM bookmarks b WHERE b.paper_id=p.id)"
    elif view in VOTE_LABELS:
        joins = JOINS
        condition = f" AND v.label={VOTE_LABELS[view]}"
    rows = c.execute(f"SELECT {fields} FROM papers p {joins} WHERE p.id IN ({marks}){condition}", page)
    by_id = {r["id"]: r for r in rows}
    return [by_id[pid] for pid in page if pid in by_id]


def ordered_page(c, key, order, offset, personalized, token=None, legacy_total=None):
    """Keep the original ranking, but recheck membership and fetch live votes and bookmarks."""
    view = key[0]
    offset = min(offset, len(order))
    rows, scores = [], {}
    while offset < len(order) and len(rows) < PAGE_SIZE:
        batch = order[offset:offset + PAGE_SIZE - len(rows)]
        scores.update(batch)
        rows.extend(page_rows(c, [pid for pid, _ in batch], view=view, with_votes=view in ("archive", "saved")))
        offset += len(batch)  # advance past skipped papers too
    more = offset < len(order)
    if more and token is None and legacy_total is None:
        token = uuid.uuid4().hex
        with _snapshots_lock:
            _snapshots[token] = (key, order, personalized)
            if len(_snapshots) > MAX_SNAPSHOTS:
                _snapshots.popitem(last=False)
    return jsonify(papers=pack(rows, scores), personalized=personalized, has_more=more,
                   total=len(order) if legacy_total is None else legacy_total, snapshot=token, next_offset=offset)


def next_page(token, key, offset):
    with _snapshots_lock:
        saved = _snapshots.get(token)
        if saved is None or saved[0] != key:
            return jsonify(error="This list has expired. Select the tab again to refresh it."), 410
        _snapshots.move_to_end(token)
        _, order, personalized = saved
    with db.db() as c:
        c.execute("BEGIN")
        return ordered_page(c, key, order, offset, personalized, token)


@app.route("/api/similar")
def similar():
    """Compare with the whole local archive, regardless of tab, filters and votes."""
    pid = request.args.get("id")
    if not pid:
        return jsonify(error="A paper ID is required."), 400
    with db.db() as c:
        c.execute("BEGIN")
        scores = rank.similar_papers(c, pid)
        if scores is None:
            if not c.execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone():
                return jsonify(error="This paper is no longer in the archive."), 404
            return jsonify(papers=[], message="This paper is not ready for comparison yet.")
        fields = ("id", "title", "authors", "published", "journal", "url", "vote")
        results = []
        for row in page_rows(c, list(scores), with_votes=True):
            paper = {key: row[key] for key in fields}
            paper["versions"] = version_links(row)
            paper["saved"] = bool(row["saved"])
            paper["seed"] = bool(row["seed"])
            paper["similarity"] = scores[row["id"]]
            results.append(paper)
    return jsonify(papers=results)


@app.route("/api/papers", methods=["GET", "POST"])
def papers():
    """The list of one tab. `sort` and `journal` (the source filter) apply to every tab.

    `sort`: "date" (newest first), "date_asc" (oldest first), "score" (best match first) or "score_asc"
    (worst match first). Date order uses publication dates except in Read later (save order)
    and Seeds (when they were added). Liked, Discarded and Read later also
    accept "published" (newest publication first) and "published_asc" (oldest first).
    New and Unvoted are papers not voted on yet. New shows papers that reached the radar in the
    last `new_days` days and meet the match threshold. Unvoted holds the rest.
    New, Unvoted, Archive, Read later, Liked and Discarded support `offset`.
    Show more sends the snapshot and next_offset of the previous response. Older clients
    can still POST the IDs already shown for Read later or Discarded.
    """
    view = request.args.get("view", "new")
    offset = max(0, request.args.get("offset", 0, type=int))
    shown = None
    if request.method == "POST":
        data = request.get_json()
        ids = data.get("shown") if isinstance(data, dict) else None
        if view not in ("disliked", "saved") or not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return jsonify(error="Expected a list of shown IDs for Discarded or Read later."), 400
        shown = set(ids)
    sort = request.args.get("sort", "score")  # the page opens on Best match first too
    journal = request.args.get("journal", "")
    query = request.args.get("q", "").strip()
    if sort not in SORTS and not (view in ("liked", "disliked", "saved") and sort in PUBLICATION_SORTS):
        sort = "date"
    if view in VOTE_LABELS:
        # Older clients may still send the generic date keys for these tabs.
        sort = {"date": "published", "date_asc": "published_asc"}.get(sort, sort)
    key = (view, sort, journal, query)
    token = request.args.get("snapshot")
    if token is not None:
        return next_page(token, key, offset)

    scores, mode = rank.score_all()
    src_sql, src_params = source_condition(journal)
    if query:
        # Match the literal phrase highlighted on the card, including e.g. 95% and x_i.
        literal = query.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        src_sql += (" AND (p.title LIKE ? ESCAPE '!' OR p.abstract LIKE ? ESCAPE '!'"
                    " OR p.authors LIKE ? ESCAPE '!')")
        src_params.extend([f"%{literal}%"] * 3)
    with db.db() as c:
        c.execute("BEGIN")
        personalized = True
        legacy_total = None
        if view in ("new", "unvoted"):
            cfg = load_config()
            # Before the first usable positive example all scores are placeholders.
            # Bypass the list filter only, leaving the saved setting and digest unchanged.
            personalized = mode in ("similarity", "classifier")
            low = rank.hide_below(cfg) if personalized else 0
            # every paper you have not voted on (and that is not a seed) is in one of the two: New if it reached the
            # radar in the last new_days days and scores at least `low` ("Low matches" in Settings), Unvoted
            # otherwise; a paper OpenAlex added months late is new when it arrives; Unvoted keeps it until you vote
            since = (datetime.now(timezone.utc) - timedelta(days=int(cfg.get("new_days") or 1))).isoformat()
            rows = c.execute(
                f"SELECT p.id, p.published, p.added, p.later FROM papers p {JOINS} "
                "WHERE v.paper_id IS NULL AND s.paper_id IS NULL AND p.embedding IS NOT NULL" + src_sql,
                src_params,
            ).fetchall()
            # "Move to Unvoted" on a card (p.later) sends a paper there at once, without a vote
            is_new = lambda r: not r["later"] and (r["added"] or "") >= since and scores.get(r["id"], 0.0) >= low
            rows = [r for r in rows if is_new(r) == (view == "new")]
            by_match = lambda pid: round(scores.get(pid, 0.0), 1)
            rows.sort(key=lambda r: (r["published"] or "", by_match(r["id"])), reverse=True)
            ids = [r["id"] for r in rows]
            arrange(ids, sort, by_match)

        elif view in VOTE_LABELS or view == "saved":
            # Sort and filter the full list, then load abstracts only for the requested page.
            if view == "saved":
                sql = "SELECT p.id FROM bookmarks b JOIN papers p ON p.id=b.paper_id WHERE 1=1"
            else:
                sql = "SELECT p.id FROM votes v JOIN papers p ON p.id=v.paper_id WHERE v.label=?"
                src_params = [VOTE_LABELS[view], *src_params]
            ids = [r[0] for r in c.execute(sql + src_sql + history_order(view, sort), src_params)]
            if shown is not None:
                legacy_total = len(ids)
                ids = [pid for pid in ids if pid not in shown]
                offset = 0
            arrange(ids, sort, lambda pid: round(scores.get(pid, 0.0), 1))

        elif view == "seeds":  # date order = most recently added first
            rows = c.execute(
                f"SELECT {COLS} FROM papers p JOIN seeds s ON s.paper_id=p.id WHERE 1=1" + src_sql
                + " ORDER BY s.ts DESC, p.published DESC",
                src_params,
            ).fetchall()
            out = pack(rows, scores)
            arrange(out, sort, lambda p: p["score"])
            return jsonify(papers=out, total=len(out))

        else:  # Archive
            sql = "SELECT p.id FROM papers p WHERE 1=1" + src_sql + " ORDER BY p.published DESC"
            ids = [r[0] for r in c.execute(sql, src_params)]
            arrange(ids, sort, lambda pid: scores.get(pid, 0.0))
        order = tuple((pid, scores.get(pid, 0.0)) for pid in ids)
        return ordered_page(c, key, order, offset, personalized, legacy_total=legacy_total)


@app.route("/api/bookmark", methods=["POST"])
def bookmark():
    """Set the desired state explicitly so retries cannot undo a save."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("saved"), bool):
        return jsonify(error="Choose whether to save this paper."), 400
    pid = data.get("id")
    if not isinstance(pid, str) or not pid.strip():
        return jsonify(error="A paper ID is required."), 400
    with db.db() as c:
        c.execute("BEGIN IMMEDIATE")
        if not c.execute("SELECT 1 FROM papers WHERE id=?", (pid,)).fetchone():
            return jsonify(error="This paper is no longer in the archive."), 404
        if data["saved"]:
            c.execute("INSERT OR IGNORE INTO bookmarks(paper_id) VALUES(?)", (pid,))
        else:
            c.execute("DELETE FROM bookmarks WHERE paper_id=?", (pid,))
    return jsonify(saved=data["saved"])


@app.route("/api/vote", methods=["POST"])
def vote():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"].strip():
        return jsonify(error="A paper ID is required."), 400
    if type(data.get("label")) is not int or data["label"] not in (-1, 0, 1):
        return jsonify(error="Invalid vote."), 400
    change = feedback.record_vote(data["id"], data["label"])
    if not change:
        return jsonify(ok=True, undo=None)
    return jsonify(ok=True, undo=change.token, undo_ms=feedback.UNDO_SECONDS * 1000,
                   previous=change.before["label"] if change.before else 0)


@app.route("/api/vote/undo", methods=["POST"])
def undo_vote():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("token"), str) or not data["token"]:
        return jsonify(error="Missing undo token."), 400
    if not feedback.undo_vote(data["token"]):
        return jsonify(error="This vote can no longer be undone."), 409
    return jsonify(ok=True)


@app.route("/api/later", methods=["POST"])
def later():
    """Move a paper from New to Unvoted without voting (it does not change the ranking)."""
    with db.db() as c:
        c.execute("UPDATE papers SET later=? WHERE id=?", (datetime.now(timezone.utc).isoformat(), request.get_json()["id"]))
    return jsonify(ok=True)


@app.route("/api/update", methods=["POST"])
def update():
    if not start_job(run_update_locked):
        return download_error()
    return jsonify(started=True)


@app.route("/api/backfill", methods=["POST"])
def backfill():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(started=False, error="Choose a backfill period."), 400
    try:
        months = min(36, max(1, int(data.get("months", 3))))
    except (TypeError, ValueError, OverflowError):
        return jsonify(started=False, error="Choose a backfill period."), 400
    with ExitStack() as reservation:
        if not _reserve_download(reservation):
            return download_error()
        # Older clients send only the number of months. New clients save and start in one request.
        result = {}
        if "settings" in data:
            try:
                changes = settings_changes(data["settings"])
            except ValueError as exc:
                return jsonify(started=False, error=str(exc)), 400
            try:
                result["settings"] = _apply_settings(data["settings"], changes)
            except (OSError, ValueError, csv.Error):
                return settings_error()
        start_job(lambda: job_backfill(months), reservation=reservation)
        return jsonify(started=True, **result)


@app.route("/api/seed", methods=["POST"])
def seed():
    ids = fetch.parse_ids(request.get_json().get("text", ""))
    if not ids:
        return jsonify(started=False, error="No arXiv ID recognized"), 400
    if not start_job(lambda: job_seed(ids)):
        return download_error()
    return jsonify(started=True, count=len(ids))


@app.route("/api/seed/remove", methods=["POST"])
def remove_seed():
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("id"), str) or not data["id"].strip():
        return jsonify(error="A paper ID is required."), 400
    with feedback.profile_lock, db.db() as c:
        c.execute("DELETE FROM seeds WHERE paper_id=?", (data["id"],))
    return jsonify(ok=True)


@app.route("/api/journals/search", methods=["POST"])
def search_journals():
    q = request.get_json().get("q", "").strip()
    if not q:
        return jsonify([])
    try:
        return jsonify(journals.search_sources(q, load_config()["contact_email"]))
    except Exception as e:
        return jsonify(error=f"{type(e).__name__}: {e}"), 502


@app.route("/api/journals/discover", methods=["POST"])
def discover_journals():
    q = request.get_json().get("q", "").strip()
    if not q:
        return jsonify([])
    try:
        return jsonify(journals.discover(q, load_config()["contact_email"]))
    except Exception as e:
        return jsonify(error=f"{type(e).__name__}: {e}"), 502


@app.route("/api/schedule/status")
def schedule_status():
    cfg = load_config()
    return jsonify(time=cfg["auto_fetch_time"], last_run=scheduler.last_run(),
                   task_installed=scheduler.task_installed())


@app.route("/api/schedule/task", methods=["POST"])
def schedule_task():
    """Commit a time change only after the scheduler accepted it."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or data.get("action") not in ("install", "update", "remove"):
        return jsonify(error="Unknown schedule action."), 400
    action = data["action"]
    try:
        with task_permissions.interactive(direct_local_request()):
            previous = load_config(create=False)["auto_fetch_time"]
            value = previous
            if action == "remove":
                if "previous" in data and str(data["previous"]) != str(previous):
                    return jsonify(error="The schedule changed on another device. Check the new schedule before removing it.",
                                   schedule_changed=True), 409
                message = scheduler.remove_task()
                installed = False
            else:
                value = scheduler.parse_time(data.get("value", previous))
                if value is None:
                    return jsonify(error="Choose a time in HH:MM format."), 400
                value = f"{value[0]:02d}:{value[1]:02d}"
                if "previous" in data and str(data["previous"]) != str(previous) and value != previous:
                    return jsonify(error="The schedule changed on another device. Review your edit in Settings.",
                                   schedule_changed=True), 409
                installed = action == "install" or scheduler.task_installed()
                if installed:
                    message = scheduler.install_task(value)
                else:
                    message = "Schedule preference saved. Choose Install to enable automatic downloads."
                if value != previous:
                    try:
                        with config_file.lock:
                            cfg = load_config(create=False)
                            save_config({**cfg, "auto_fetch_time": value})
                    except (OSError, ValueError):
                        if installed:
                            return jsonify(error="The task changed but settings could not be saved. Check file permissions and retry."), 500
                        return settings_error()
            return jsonify(message=message, task_installed=installed, value=value)
    except PermissionError as exc:
        return jsonify(error=str(exc)), 403
    except (OSError, RuntimeError, ValueError) as exc:
        return jsonify(error=str(exc)), 500


@app.route("/api/digest/test", methods=["POST"])
def digest_test():
    """Send the digest now, to try the email / Telegram settings. It does not count as a real digest."""
    try:
        message = digest.send_digest(load_config(), test=True)
    except Exception as e:
        return jsonify(error=str(e)), 500
    return jsonify(message=message or "There is nothing to send: no unvoted paper reaches the minimum match (or press Fetch new first).")


@app.route("/api/digest/telegram-chat", methods=["POST"])
def digest_telegram_chat():
    """Find your Telegram chat id: write anything to your bot first, then call this."""
    token = ((request.get_json() or {}).get("token") or load_config()["telegram_token"]).strip()
    if not token:
        return jsonify(error="Paste the bot token first."), 400
    try:
        return jsonify(chats=digest.detect_chat_ids(token))
    except Exception as e:
        return jsonify(error=str(e)), 502


@app.route("/api/openalex/budget")
def openalex_budget():
    load_config()  # makes sure the current key (or no key) is the one in use
    return jsonify(journals.budget())


IDLE_GRACE = 6   # seconds without any open page before the app quits (a reload is much shorter)
KEEPALIVE = 2    # seconds between the tiny messages that let the server notice a closed page
_open_pages = 0
_page_seen = False   # becomes True the first time a page connects: before that the app never quits
_idle_since = None   # when the last open page went away
_pages_lock = threading.Lock()


def quit_app() -> None:
    print("The window was closed: shutting down.", flush=True)
    os._exit(0)


@app.route("/api/alive")
def alive():
    """The page keeps this request open for as long as it is open; closing the window drops it."""
    def stream():
        global _open_pages, _page_seen, _idle_since
        with _pages_lock:
            _open_pages += 1
            _page_seen, _idle_since = True, None
        try:
            while True:
                yield ": open\n\n"
                time.sleep(KEEPALIVE)
        finally:  # runs when the browser closes the connection
            with _pages_lock:
                _open_pages -= 1
                if _open_pages == 0:
                    _idle_since = time.time()
    return Response(stream(), mimetype="text/event-stream", headers={"Cache-Control": "no-cache"})


def idle_watcher() -> None:
    """Quit once the last page has been gone for IDLE_GRACE seconds, but never in the middle of a download."""
    while True:
        time.sleep(1)
        with _pages_lock:
            gone = (_page_seen and _open_pages == 0 and _idle_since is not None
                    and time.time() - _idle_since >= IDLE_GRACE)
        # server mode (Settings > Phone) keeps the app on for the phone
        if gone and not status["running"] and load_config()["quit_on_close"] and not phone.autostart_installed():
            quit_app()
            return  # only reached when quit_app is replaced in a test


@app.route("/api/status")
def get_status():
    background = [m["message"] for m in (title_search, highlight.state) if m["running"]]
    return jsonify({**status, "background": " · ".join(background)})


def direct_local_request() -> bool:
    forwarded = ("Forwarded", "X-Forwarded-For", "X-Forwarded-Host", "X-Forwarded-Proto",
                 "X-Real-IP", "Tailscale-User-Login")
    return (request.remote_addr == "127.0.0.1" and request.host.partition(":")[0].lower() in ("localhost", "127.0.0.1")
            and not any(header in request.headers for header in forwarded)
            and (not request.origin or request.origin == request.host_url.rstrip("/")))


@app.route("/api/export-csv", methods=["POST"])
def export_csv():
    """Download only the selected list from this PC. Never serve an arbitrary file."""
    if not direct_local_request():
        return jsonify(error="Open Article Radar on this PC to export CSV files."), 403
    name = request.form.get("file")
    if name not in csv_export.FILES:
        return jsonify(error="Choose a list to export."), 400
    try:
        with db.db() as c:
            content = csv_export.render(name, c)
    except (OSError, sqlite3.Error, ValueError, csv.Error):
        return jsonify(error="Could not read the selected list. Please try again."), 500
    return Response(content, mimetype="text/csv", headers={
        "Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    })


@app.route("/api/backups", methods=["GET", "POST"])
def backups():
    """Only show the local backup controls on this computer. Never serve a ZIP over HTTP."""
    if not direct_local_request():
        return jsonify(error="Open Article Radar on this PC to manage backups."), 403
    try:
        if request.method == "GET":
            files = [{"name": p.name, "created": local_backup.timestamp(p).isoformat(), "size": p.stat().st_size}
                     for p in local_backup.available()]
            return jsonify(files=files, folder=str(local_backup.directory()), warning=status.get("backup_error"))
        data = request.get_json()
        if data.get("confirm") is not True:
            return jsonify(error="Confirm the restore first."), 400
        # Hold both locks for the entire restore, including the journal list.
        with scheduler.download_lock() as download, scheduler.abstracts_lock() as abstracts:
            if status["running"] or not download or not abstracts:
                return jsonify(error="Wait for the current download to finish, then try again."), 409
            result = local_backup.restore(data.get("name"))
            # Other tabs must fetch a ranking based on the restored profile.
            with _snapshots_lock:
                _snapshots.clear()
            status.pop("backup_error", None)
            return jsonify(result)
    except Exception as e:
        return jsonify(error=f"Local backup error ({type(e).__name__}). Check the ZIP and write access to the data folder."), 400


def settings_changes(data, *, setup=False):
    """Validate the submitted fields before opening or migrating the profile."""
    if not isinstance(data, dict):
        raise ValueError("Expected settings.")
    changes = {}
    if "categories" in data:
        categories = data["categories"]
        if setup and isinstance(categories, str):
            categories = categories.split(",")
        elif setup or not isinstance(categories, list) or not all(isinstance(c, str) for c in categories):
            raise ValueError("Check the arXiv categories.")
        cats = [c.strip() for c in categories if c.strip()]
        if cats:
            changes["categories"] = cats
    if "auto_fetch_time" in data:
        parsed = scheduler.parse_time(data["auto_fetch_time"])
        if parsed is None:
            raise ValueError("Enter a valid daily fetch time in HH:MM format.")
        changes["auto_fetch_time"] = f"{parsed[0]:02d}:{parsed[1]:02d}"
    flags = (("fetch_on_start", "daily", "desktop") if setup else
             ("fetch_on_start", "digest_enabled", "email_enabled", "telegram_enabled"))
    for key in flags:
        if key in data:
            if not isinstance(data[key], bool):
                raise ValueError("Check the selected options and try again.")
            if key not in ("daily", "desktop"):
                changes[key] = data[key]
    if setup:
        if not isinstance(data.get("seeds", ""), str):
            raise ValueError("Enter seed papers as text.")
        changes.setdefault("fetch_on_start", True)
        changes["setup_done"] = True
        return changes

    for key, label, lo, hi in (
        ("days_back", "Days to search", 1, None),
        ("journals_days_back", "Days to search for journals", 1, None),
        ("digest_every_days", "Digest interval", 1, 365),
        ("digest_top_n", "Digest size", 1, 100),
        ("digest_min_score", "Minimum digest score", 0, 100),
        ("hide_below_score", "Match threshold", 0, 100),
        ("new_days", "Days in New", 1, 365),
        ("smtp_port", "SMTP port", 1, 65535),
    ):
        if key in data:
            value = str(data[key]).strip()
            if not re.fullmatch(r"[0-9]+", value) or int(value) < lo or (hi and int(value) > hi):
                bounds = f"from {lo} to {hi}" if hi else f"of at least {lo}"
                raise ValueError(f"{label} must be a whole number {bounds}.")
            changes[key] = int(value)
    for key in ("openalex_api_key", "email_to", "smtp_host", "smtp_user", "smtp_password",
                "telegram_token", "telegram_chat_id"):
        if key in data:
            if not isinstance(data[key], str):
                raise ValueError("Check the OpenAlex and delivery settings. These fields must contain text.")
            changes[key] = data[key].strip()
    if "smtp_security" in data:
        if data["smtp_security"] not in ("starttls", "ssl", "none"):
            raise ValueError("Choose a valid SMTP security option.")
        changes["smtp_security"] = data["smtp_security"]
    for field in ("journals", "journals_base"):
        if field not in data:
            continue
        if not isinstance(data[field], list):
            raise ValueError("Expected a list of journals.")
        for number, row in enumerate(data[field], 1):
            if (not isinstance(row, dict) or not isinstance(row.get("name"), str) or not row["name"].strip()
                    or not isinstance(row.get("id"), str) or not isinstance(row.get("enabled", True), bool)):
                raise ValueError(f"Check the name, ID and enabled option for journal {number}.")
            days = row.get("days")
            if days not in (None, "") and (not re.fullmatch(r"[0-9]+(?:\.0+)?", str(days).strip())
                                           or not 1 <= float(days) <= journallist.MAX_DAYS):
                raise ValueError(f"Journal {number} needs a whole number of days from 1 to {journallist.MAX_DAYS}.")
    return changes


@app.errorhandler(settings_sync.SettingsConflict)
def settings_conflict(error):
    return jsonify(started=False, error=str(error), settings_conflicts=error.keys), 409


@app.errorhandler(source_merge.SourceConflict)
def source_conflict(error):
    return jsonify(started=False, error=str(error), source_merge=error.plan), 409


@app.route("/api/config", methods=["POST"])
def set_config():
    data = request.get_json(silent=True)
    try:
        changes = settings_changes(data)
    except ValueError as exc:
        return jsonify(error=str(exc)), 400
    try:
        return jsonify(_apply_settings(data, changes))
    except (OSError, ValueError, csv.Error):
        return settings_error()


def _apply_settings(data, changes):
    with config_file.lock:
        cfg = load_config(create=False)
        settings_sync.check_edits(data.get("settings_base"), cfg, changes)
        cfg.update(changes)
        legacy = cfg.pop("journals", None)
        rows = data.get("journals")
        if rows is None and not journallist.FILE.exists():
            rows = legacy or DEFAULT_JOURNALS  # migrate as part of this save
        if rows is None:
            saved = journallist.read()
            save_config(cfg)
        else:
            saved = save_config(cfg, rows, original=data.get("journals_base"))
        return {**cfg, "journals": saved}


def check_backup() -> None:
    """Keep the app running if the local backup fails and retry at the next check."""
    try:
        local_backup.weekly()
        status.pop("backup_error", None)
    except Exception as e:
        status["backup_error"] = f"Local backup failed ({type(e).__name__}). Check the data folder."


def backup_watcher() -> None:
    """The startup check has already run. Keep checking even with automatic downloads off."""
    while True:
        time.sleep(3600)
        check_backup()


def start_up(cfg: dict) -> bool:
    """What the app does by itself when it starts: Fetch new, if that option is on. True if a download started."""
    check_backup()
    start_highlights(cfg)  # the abstracts still without a key sentence (it waits for the download, if any)
    # first start: the welcome page starts the first download, with the settings you confirm there
    return bool(cfg.get("fetch_on_start")) and not needs_setup(cfg) and start_job(run_update_locked)


def tray_text() -> str:
    """Tooltip of the tray icon: that it is on, what it is doing, when it last fetched."""
    if radar_server.restart_requested.is_set():
        return "Article Radar: restart pending, waiting for current work to finish"
    if status["running"]:
        return f"Article Radar: on, {status['message']}"
    last = scheduler.last_run()
    return "Article Radar: on" + (f" · last automatic fetch {last}" if last else "") + " · click to open"


def tray_problem() -> "str | None":
    """What needs a look, for the red tray icon; None when all is well (orange icon). In order: the last download
    started in the app failed; arXiv denied access and the app is pausing it; the last automatic fetch wrote an
    ERROR in data/auto_fetch.log and no fetch has worked since."""
    if status["running"]:
        return None
    if status.get("error"):
        return f"the last download failed ({status['error']})"
    until = fetch.denied_until()
    if until:
        return f"arXiv denied access (HTTP 403); next try at {until.astimezone():%H:%M}"
    try:
        with open(db.DB_PATH.parent / "auto_fetch.log", encoding="utf-8") as f:
            last = f.read().rstrip("\n").rsplit("\n", 1)[-1]
        when = datetime.strptime(last[:16], "%Y-%m-%d %H:%M")
    except (OSError, ValueError):
        return None
    ok_since = status.get("fetched_ok_at")
    if "ERROR" in last and not (ok_since and ok_since > when):
        return f"the automatic fetch of {when:%d/%m %H:%M} had an error (see data/auto_fetch.log)"
    return None


def fetch_on_open() -> bool:
    """A tray click requests a manual fetch, independently of the startup preference."""
    if status.get("running") or radar_server.restart_requested.is_set():
        return False
    try:
        return not needs_setup(load_config()) and start_job(run_update_locked)
    except Exception as exc:
        # A settings or worker error must not prevent access to the page.
        status["error"] = f"Could not start the download ({type(exc).__name__}). Try Fetch new again."
        return False


def show_tray() -> bool:
    return tray.start(f"http://127.0.0.1:{phone.PORT}", on_open=fetch_on_open,
                      restart=radar_server.restart_requested.set, describe=tray_text, problem=tray_problem)


def already_running() -> bool:
    """True if Article Radar already answers on its port (for example the server started at sign-in)."""
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", phone.PORT)) == 0


if __name__ == "__main__":
    # --server: started at sign-in for the phone (Settings > Phone, or install_server_autostart.bat): no browser
    # window, and it never quits when a page is closed. Without it: the usual app, opened from run.bat.
    server = "--server" in sys.argv
    open_browser = not server and "--no-browser" not in sys.argv
    url = f"http://127.0.0.1:{phone.PORT}"
    if already_running():  # the server is on: just show it
        if open_browser:
            webbrowser.open(url)
            print(f"Article Radar is already running at {url}: opened it in the browser.")
        sys.exit(0)
    db.init()
    start_up(load_config())  # in the background: the page shows its progress like a Fetch new pressed by hand
    threading.Thread(target=backup_watcher, daemon=True).start()
    threading.Thread(target=rename_from_arxiv_radar, daemon=True).start()
    if not server:
        threading.Thread(target=idle_watcher, daemon=True).start()  # quits when the browser window is closed
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    if server or phone.autostart_installed():  # opened from run.bat in server mode: it stays on, so the icon too
        show_tray()
    print(f"Article Radar running at {url}" + (" (server mode)" if server else "  (press Ctrl+C to quit)"))
    try:
        radar_server.serve(app, phone.PORT, status)
    finally:
        tray.stop()
