"""Highlight the key sentence of each abstract (what the paper does), like Scholar Inbox does.

A small classifier learns the role of a sentence (task, problem, idea, result, other) from the labelled
abstracts that Scholar Inbox publishes (github.com/avg-dev/scholar_inbox_datasets, CC BY-NC-ND 4.0).
The data and the trained classifier are NOT part of this repository: the app downloads the data and trains
the classifier on your PC the first time (about three minutes), then keeps both in data/.
Without them (no network) a simpler rule is used: the first sentence like "we present / here we ...".

The chosen sentence is stored in papers.hl as "start:end" (character positions in the abstract), "-" when
there is none; a trailing "r" marks a result of the simple rule, redone once the classifier exists.
"""
from __future__ import annotations

import collections
import csv
import pickle
import re
import threading
import time
import urllib.request

import numpy as np

import db
import embed

DATA_URL = "https://raw.githubusercontent.com/avg-dev/scholar_inbox_datasets/main/data/abstract_sentences.csv"
VERSION = 1
CHUNK = 16  # abstracts embedded together

# a sentence that says what the paper does: "We present ...", "Here, we report ...", "This study proposes ..."
CUE = re.compile(
    r"\b(we|this (work|study|paper|letter|note|article)|here,? we|in this (work|study|paper|letter|note|article),? we)\s+"
    r"(present|propose|report|introduce|demonstrate|show|develop|derive|prove|establish|consider|investigate|study|"
    r"construct|design|realize|provide|identify|reveal|find)", re.I)
CUE_BONUS = 0.25
ABBR = ["e.g.", "i.e.", "et al.", "Fig.", "Figs.", "Eq.", "Eqs.", "Ref.", "Refs.", "vs.", "approx.", "resp.", "cf.", "Sec.", "No."]


def data_file():
    return db.DB_PATH.parent / "abstract_sentences.csv"


def model_file():
    return db.DB_PATH.parent / "highlighter.pkl"


def sentences(text: str) -> list[tuple[int, int]]:
    """(start, end) character positions of the sentences of an abstract."""
    t = text
    for a in ABBR:  # same length, so positions do not move
        t = t.replace(a, a.replace(".", "\x00"))
    spans, start = [], 0
    for m in re.finditer(r"[.!?](?=\s+[A-Z0-9\\$(\[])", t):
        spans.append((start, m.end()))
        start = m.end()
    spans.append((start, len(text)))
    out = []
    for s, e in spans:
        while s < e and text[s].isspace():
            s += 1
        while e > s and text[e - 1].isspace():
            e -= 1
        if e - s > 3:
            out.append((s, e))
    return out


def _features(texts: list[str], where: list[tuple[int, int]], model_name: str) -> np.ndarray:
    """Sentence embedding plus its place in the abstract (first, last, how far in)."""
    pos = np.array([[k / max(1, n - 1), float(k == 0), float(k == n - 1)] for k, n in where], dtype=np.float32)
    return np.hstack([embed.encode(texts, model_name), pos * 2])


def _download() -> bool:
    if data_file().exists():
        return True
    try:
        tmp = data_file().with_suffix(".part")
        with urllib.request.urlopen(DATA_URL, timeout=60) as r:
            tmp.write_bytes(r.read())
        tmp.replace(data_file())
        return True
    except Exception:
        return False


def _train(model_name: str):
    from sklearn.linear_model import LogisticRegression

    by_abs = collections.defaultdict(list)
    with open(data_file(), encoding="utf-8") as f:
        for r in csv.DictReader(f):
            if r["arxiv_id"].strip():
                by_abs[r["abstract"]].append((int(r["start_idx"]), int(r["end_idx"]), r["label"]))
    texts, where, labels = [], [], []
    for abstract, spans in by_abs.items():
        ss = sentences(abstract)
        lab, best = ["other"] * len(ss), [0] * len(ss)
        for a, b, label in spans:  # a labelled piece of text marks the sentence it overlaps most
            for k, (s, e) in enumerate(ss):
                ov = min(b, e) - max(a, s)
                if ov > best[k] and ov >= 0.3 * min(b - a, e - s):
                    best[k], lab[k] = ov, label
        for k, (s, e) in enumerate(ss):
            texts.append(abstract[s:e]); where.append((k, len(ss))); labels.append(lab[k])
    clf = LogisticRegression(C=2, max_iter=3000, class_weight="balanced")
    clf.fit(_features(texts, where, model_name), labels)
    return clf


def load(model_name: str, train: bool = True, say=None):
    """The classifier for this embedding model: from data/, else downloaded and trained now. None if impossible."""
    try:
        with open(model_file(), "rb") as f:
            saved = pickle.load(f)
        if saved.get("model") == model_name and saved.get("version") == VERSION:
            return saved["clf"]
    except Exception:
        pass
    if not train or not _download():
        return None
    if say:
        say("Highlights: training the sentence classifier, once (about three minutes)…")
    clf = _train(model_name)
    with open(model_file(), "wb") as f:
        pickle.dump({"model": model_name, "version": VERSION, "clf": clf}, f)
    with db.db() as c:  # a new classifier: every highlight is chosen again
        c.execute("UPDATE papers SET hl=NULL")
    return clf


def _rule(abstract: str, ss) -> str:
    for s, e in ss:
        if CUE.search(abstract[s:e]):
            return f"{s}:{e}r"
    return "-r"


def choose(abstracts: list[str], clf, model_name: str) -> list[str]:
    """The stored value for each abstract: "start:end" of its key sentence, or "-"."""
    splits = [sentences(a or "") for a in abstracts]
    if clf is None:
        return [_rule(a, ss) if a else "-r" for a, ss in zip(abstracts, splits)]
    texts, where, owner = [], [], []
    for i, (a, ss) in enumerate(zip(abstracts, splits)):
        for k, (s, e) in enumerate(ss):
            texts.append(a[s:e]); where.append((k, len(ss))); owner.append(i)
    out = ["-"] * len(abstracts)
    if not texts:
        return out
    p = clf.predict_proba(_features(texts, where, model_name))[:, list(clf.classes_).index("idea")]
    p = p + np.array([CUE_BONUS if CUE.search(t) else 0.0 for t in texts])
    owner = np.array(owner)
    for i, ss in enumerate(splits):
        m = np.flatnonzero(owner == i)
        if len(m) >= 2:  # a one-sentence abstract has nothing to point at
            s, e = ss[int(p[m].argmax())]
            out[i] = f"{s}:{e}"
    return out


def todo(c, with_model: bool, limit: int, everything: bool = False):
    """Papers to (re)do: New/Unvoted first (newest first), then Liked and Seeds; Discarded are skipped,
    unless `everything` (a one-off run over the whole archive, see data/highlights_now.py)."""
    redo = "p.hl IS NULL OR p.hl LIKE '%r'" if with_model else "p.hl IS NULL"
    which = "" if everything else " AND (v.label IS NULL OR v.label=1 OR s.paper_id IS NOT NULL)"
    return c.execute(
        f"SELECT p.id, p.abstract FROM papers p LEFT JOIN votes v ON v.paper_id=p.id "
        f"LEFT JOIN seeds s ON s.paper_id=p.id "
        f"WHERE ({redo}){which} "
        f"ORDER BY (v.paper_id IS NULL AND s.paper_id IS NULL) DESC, p.added DESC LIMIT ?", (limit,)).fetchall()


def fill(model_name: str, max_minutes: float | None = None, should_pause=lambda: False,
         progress=None, say=None, everything: bool = False) -> int:
    """Choose the key sentence of the papers that do not have one yet. Returns how many were done."""
    clf = load(model_name, say=say)
    t0, done = time.time(), 0
    with db.db() as c:
        total = len(todo(c, clf is not None, 10**9, everything))
    while True:
        if max_minutes is not None and time.time() - t0 >= max_minutes * 60:
            break
        while should_pause():  # a download is computing embeddings too: let it go first
            time.sleep(5)
        with db.db() as c:
            rows = todo(c, clf is not None, CHUNK, everything)
        if not rows:
            break
        values = choose([r["abstract"] or "" for r in rows], clf, model_name)
        with db.db() as c:
            c.executemany("UPDATE papers SET hl=? WHERE id=?", [(v, r["id"]) for v, r in zip(values, rows)])
        done += len(rows)
        if progress:
            progress(done, max(total, done))
    return done


def span(value) -> list[int] | None:
    """The stored value as [start, end] for the page, or None."""
    m = re.fullmatch(r"(\d+):(\d+)r?", value or "")
    return [int(m.group(1)), int(m.group(2))] if m else None


state = {"running": False, "message": ""}
_guard = threading.Lock()


def start(model_name: str, should_pause=lambda: False) -> bool:
    """fill() in a background thread of the app; False if it is already running."""
    with _guard:
        if state["running"]:
            return False
        state.update(running=True, message="Highlights: choosing the key sentence of each abstract…")

    def run():
        try:
            n = fill(model_name, should_pause=should_pause,
                     progress=lambda d, t: state.update(message=f"Highlights in the background: {d}/{t} abstracts"),
                     say=lambda m: state.update(message=m))
            state["message"] = f"Highlights: {n} abstracts done"
        except Exception as e:
            state["message"] = f"Highlights failed: {type(e).__name__}: {e}"
        finally:
            state["running"] = False

    threading.Thread(target=run, daemon=True).start()
    return True
