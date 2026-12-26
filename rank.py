"""Relevance score: similarity to your liked papers at first, a classifier once there are enough examples.

The switch point and the classifier settings come from a benchmark on 80 real users' rating histories
(the Scholar Inbox dataset). With few examples a classifier learns noise and ranks worse than the plain
similarity to the positives, so the classifier only takes over from CLASSIFIER_FROM labelled examples
on, and the negatives are ignored before that (subtracting them made the ranking worse).
"""
import threading
from typing import NamedTuple

import numpy as np
from sklearn.linear_model import LogisticRegression

from db import db, ranking_revision
from pipeline import load_embeddings

MIN_PER_CLASS = 5        # at least this many positives and negatives for the classifier
CLASSIFIER_FROM = 120    # labelled examples (positives + negatives, seeds included) before it takes over
C = 10.0                 # classifier regularisation: less regularised than the default 1.0 ranked better


def _mode(positives: int, negatives: int) -> str:
    if min(positives, negatives) >= MIN_PER_CLASS and positives + negatives >= CLASSIFIER_FROM:
        return "classifier"
    return "similarity" if positives else "no seeds"


def score(X: np.ndarray, pos: list[int], neg: list[int]) -> tuple[np.ndarray, str]:
    """Score (0-100) of every row of X, given the row numbers of the positive and negative examples.

    Pure function of the embeddings and the examples: it is what score_all() uses, and what the
    benchmark calls. Returns (scores, mode).
    """
    if _mode(len(pos), len(neg)) == "classifier":
        rows = pos + neg
        y = np.array([1] * len(pos) + [0] * len(neg))
        clf = LogisticRegression(C=C, class_weight="balanced", max_iter=1000).fit(X[rows], y)
        return clf.predict_proba(X)[:, 1] * 100, "classifier"
    if pos:
        pc = X[pos].mean(axis=0)
        s = X @ (pc / np.linalg.norm(pc))
        lo, hi = s.min(), s.max()
        return (s - lo) / (hi - lo + 1e-9) * 100, "similarity"
    return np.zeros(len(X)), "no seeds"


def hide_below(cfg: dict) -> int:
    """Papers you have not voted on whose score is below this skip New and wait in Unvoted (0 = all in New)."""
    try:
        return max(0, min(100, int(cfg.get("hide_below_score") or 0)))
    except (TypeError, ValueError):
        return 0


class _Ranking(NamedTuple):
    revision: bytes
    scores: dict[str, float]
    mode: str
    similarities: dict[str, float]


_cache = None
_lock = threading.Lock()


def current_mode(c) -> str:
    """The header needs only the mode, even after a vote invalidates the scores."""
    cached = _cache
    if cached is not None and cached.revision == ranking_revision(c):
        return cached.mode
    # Match the training set: only embedded papers, with votes taking precedence over seeds.
    n, positives, negatives = c.execute(
        "SELECT COUNT(*), COUNT(CASE WHEN v.label=1 OR "
        "(s.paper_id IS NOT NULL AND v.label IS NOT -1) THEN 1 END), "
        "COUNT(CASE WHEN v.label=-1 THEN 1 END) "
        "FROM papers p LEFT JOIN votes v ON v.paper_id=p.id LEFT JOIN seeds s ON s.paper_id=p.id "
        "WHERE p.embedding IS NOT NULL"
    ).fetchone()
    return _mode(positives, negatives) if n else "empty"


def score_all() -> tuple[dict[str, float], str]:
    """Return scores and mode without exposing the shared cache to mutation."""
    result = _ranking()
    return result.scores.copy(), result.mode


def digest_scores() -> tuple[dict[str, float], dict[str, float]]:
    """Return normal match scores and, only in classifier mode, similarity to the positives."""
    result = _ranking()
    return result.scores.copy(), result.similarities.copy()


def _ranking() -> _Ranking:
    """One result per process. Concurrent requests share a single fit for each revision."""
    global _cache
    with _lock:
        with db() as c:
            c.execute("BEGIN")
            revision = ranking_revision(c)
            if _cache is not None and _cache.revision == revision:
                return _cache
            ids, X = load_embeddings(c)
            votes = {r["paper_id"]: r["label"] for r in c.execute("SELECT paper_id, label FROM votes")}
            seeds = {r["paper_id"] for r in c.execute("SELECT paper_id FROM seeds")}
        # Release SQLite before fitting. A concurrent change will have a different revision.
        _cache = _compute(revision, ids, X, votes, seeds)
        return _cache


def _compute(revision, ids, X, votes, seeds) -> _Ranking:
    if not ids:
        return _Ranking(revision, {}, "empty", {})
    # seeds are positives, unless you later discarded them with a thumbs-down
    neg_ids = {p for p, l in votes.items() if l == -1}
    pos_ids = (seeds | {p for p, l in votes.items() if l == 1}) - neg_ids

    index = {pid: i for i, pid in enumerate(ids)}
    pos = [index[p] for p in pos_ids if p in index]
    neg = [index[p] for p in neg_ids if p in index]

    s, mode = score(X, pos, neg)
    similarities = {}
    if mode == "classifier":
        # With no negatives, score() uses the same positive profile as at first start.
        sim, _ = score(X, pos, [])
        similarities = {pid: float(sim[i]) for pid, i in index.items()}
    return _Ranking(revision, {pid: float(s[i]) for pid, i in index.items()}, mode, similarities)
