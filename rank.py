"""Relevance score: similarity to your liked papers at first, a classifier once there are enough examples.

The switch point and the classifier settings come from a benchmark on 80 real users' rating histories
(the Scholar Inbox dataset). With few examples a classifier learns noise and ranks worse than the plain
similarity to the positives, so the classifier only takes over from CLASSIFIER_FROM labelled examples
on, and the negatives are ignored before that (subtracting them made the ranking worse).
"""
import numpy as np
from sklearn.linear_model import LogisticRegression

from db import db
from pipeline import load_embeddings

MIN_PER_CLASS = 5        # at least this many positives and negatives for the classifier
CLASSIFIER_FROM = 120    # labelled examples (positives + negatives, seeds included) before it takes over
C = 10.0                 # classifier regularisation: less regularised than the default 1.0 ranked better


def score(X: np.ndarray, pos: list[int], neg: list[int]) -> tuple[np.ndarray, str]:
    """Score (0-100) of every row of X, given the row numbers of the positive and negative examples.

    Pure function of the embeddings and the examples: it is what score_all() uses, and what the
    benchmark calls. Returns (scores, mode).
    """
    if len(pos) >= MIN_PER_CLASS and len(neg) >= MIN_PER_CLASS and len(pos) + len(neg) >= CLASSIFIER_FROM:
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


def score_all() -> tuple[dict[str, float], str]:
    """Returns ({id: score 0-100}, mode)."""
    scores, mode, _ = _score_all(include_similarity=False)
    return scores, mode


def digest_scores() -> tuple[dict[str, float], dict[str, float]]:
    """Return normal match scores and, only in classifier mode, similarity to the positives."""
    scores, _, similarities = _score_all(include_similarity=True)
    return scores, similarities


def _score_all(*, include_similarity: bool) -> tuple[dict[str, float], str, dict[str, float]]:
    """Use one set of embeddings, votes and seeds for both rankings."""
    ids, X = load_embeddings()
    if not ids:
        return {}, "empty", {}

    with db() as c:
        votes = {r["paper_id"]: r["label"] for r in c.execute("SELECT paper_id, label FROM votes")}
        seeds = {r["paper_id"] for r in c.execute("SELECT paper_id FROM seeds")}

    # seeds are positives, unless you later discarded them with a thumbs-down
    neg_ids = {p for p, l in votes.items() if l == -1}
    pos_ids = (seeds | {p for p, l in votes.items() if l == 1}) - neg_ids

    index = {pid: i for i, pid in enumerate(ids)}
    pos = [index[p] for p in pos_ids if p in index]
    neg = [index[p] for p in neg_ids if p in index]

    s, mode = score(X, pos, neg)
    similarities = {}
    if include_similarity and mode == "classifier":
        # With no negatives, score() uses the same positive profile as at first start.
        sim, _ = score(X, pos, [])
        similarities = {pid: float(sim[i]) for pid, i in index.items()}
    return {pid: float(s[i]) for pid, i in index.items()}, mode, similarities
