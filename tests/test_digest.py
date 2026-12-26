"""Offline regression tests for the hybrid digest. Run with python -m unittest discover -s tests."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

import db
import digest
import rank


class DigestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = patch.object(db, "DB_PATH", Path(tmp.name) / "papers.db")
        path.start()
        self.addCleanup(path.stop)
        db.init()
        self.now = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)
        self.cfg = dict(digest_every_days=1, days_back=1, journals_days_back=1,
                        digest_top_n=5, hide_below_score=5, digest_min_score=20)

    def add(self, pid, vector=(1, 0), age=0):
        stamp = (self.now - timedelta(hours=age)).isoformat()
        with db.db() as c:
            c.execute("INSERT INTO papers(id,title,authors,published,added,url,embedding) VALUES(?,?,?,?,?,?,?)",
                      (pid, pid, "Author", stamp, stamp, "https://example.org/" + pid,
                       np.array(vector, dtype=np.float32).tobytes()))

    def test_hybrid_filters_and_display(self):
        scores = dict(a=99, b=98, c=97, d=96, e=95, f=60, g=40, weak=19, hidden=4,
                      voted=100, seed=100, later=100, sent=100, old=100)
        for pid in scores:
            self.add(pid, age=72 if pid == "old" else 0)
        with db.db() as c:
            c.execute("INSERT INTO votes(paper_id,label) VALUES('voted',1)")
            c.execute("INSERT INTO seeds(paper_id) VALUES('seed')")
            c.execute("UPDATE papers SET later=added WHERE id='later'")
            c.execute("INSERT INTO digest_sent(paper_id) VALUES('sent')")
        # The most similar eligible paper is already first. The next one ranks seventh by match.
        similar = {**scores, "a": 100, "e": 45, "f": 70, "g": 90, "weak": 99, "hidden": 99}
        with patch.object(rank, "digest_scores", return_value=(scores, similar)):
            picks, total = digest.pick_papers(self.cfg, self.now)
            self.assertEqual(total, 8)
            self.assertEqual([p["id"] for p in picks], list("abcdg"))
            self.assertEqual(picks[-1]["score"], 40)
            self.assertTrue(picks[-1]["similarity_pick"])
            _, text, html = digest.render_email(picks, total, self.cfg)
            telegram = "".join(digest.render_telegram(picks, total, self.cfg))
            for body in (text, html, telegram):
                self.assertEqual(body.count("Similar to your favorites"), 1)
            digest.mark_sent(picks, self.now.date())
            remaining, _ = digest.pick_papers(self.cfg, self.now)
            self.assertEqual([p["id"] for p in remaining], ["e", "f"])
            preview, _ = digest.pick_papers(self.cfg, self.now, include_sent=True)
            self.assertEqual(preview[0]["id"], "sent")

    def test_order_and_sizes(self):
        papers = [dict(id=i, published=str(i)) for i in range(6)]
        similar = {i: 1 for i in range(6)}
        self.assertEqual(digest._select(papers, {}, 5), papers[:5])
        self.assertEqual(digest._select(papers, similar, 1), papers[:1])
        self.assertEqual(digest._select(papers, similar, 6), papers)
        self.assertEqual(digest._select(papers, similar, 9), papers)
        self.assertEqual(digest._select([], similar, 5), [])
        self.assertEqual([p["id"] for p in digest._select(papers, similar, 3)], [0, 1, 5])

    def test_classifier_and_similarity_use_one_snapshot(self):
        self.assertEqual(rank.digest_scores(), ({}, {}))
        self.add("seed")
        self.add("discarded_seed", (0, 1))
        self.add("candidate", (0.8, 0.6))
        with db.db() as c:
            c.executemany("INSERT INTO seeds(paper_id) VALUES(?)", [("seed",), ("discarded_seed",)])
            c.execute("INSERT INTO votes(paper_id,label) VALUES('discarded_seed',-1)")
        normal, mode = rank.score_all()
        self.assertEqual(mode, "similarity")
        self.assertEqual(rank.digest_scores(), (normal, {}))
        examples = [(str(i), 1 if i % 2 == 0 else -1) for i in range(rank.CLASSIFIER_FROM - 2)]
        vectors = {1: np.array([1, 0], dtype=np.float32), -1: np.array([0, 1], dtype=np.float32)}
        with db.db() as c:
            c.executemany("INSERT INTO papers(id,embedding) VALUES(?,?)",
                          [(pid, vectors[label].tobytes()) for pid, label in examples])
            c.executemany("INSERT INTO votes(paper_id,label) VALUES(?,?)", examples)
        with patch.object(rank, "load_embeddings", wraps=rank.load_embeddings) as load:
            with db.db() as c:
                self.assertEqual(rank.current_mode(c), "classifier")
            load.assert_not_called()
            normal, mode = rank.score_all()
            self.assertEqual(mode, "classifier")
            scores, similar = rank.digest_scores()
            load.assert_called_once()
        self.assertEqual(scores, normal)
        self.assertAlmostEqual(similar["candidate"], 80.0, places=4)
        self.assertEqual(similar["discarded_seed"], 0)
