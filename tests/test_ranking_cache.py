"""Verify score reuse and invalidation on isolated SQLite databases."""
import sqlite3
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

import numpy as np

import db
import feedback
import local_backup
import pipeline
import rank


class RankingCacheTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = patch.object(db, "DB_PATH", Path(tmp.name) / "papers.db")
        path.start()
        self.addCleanup(path.stop)
        db.init()
        self.x = np.array([1, 0], dtype=np.float32).tobytes()
        self.y = np.array([0, 1], dtype=np.float32).tobytes()
        with db.db() as c:
            c.executemany("INSERT INTO papers(id,embedding) VALUES(?,?)",
                          [("a", self.x), ("b", self.y), ("c", None)])

    def mode(self):
        with db.db() as c:
            return rank.current_mode(c)

    def test_header_does_not_fit_and_counts_only_embedded_examples(self):
        pipeline.add_seeds(["a", "c", "missing"])
        pipeline.set_votes(["a"], -1)
        with patch.object(rank, "load_embeddings", wraps=rank.load_embeddings) as load:
            self.assertEqual(self.mode(), "no seeds")
            pipeline.set_votes(["b"], 1)
            self.assertEqual(self.mode(), "similarity")
            load.assert_not_called()
            self.assertEqual(rank.score_all()[1], self.mode())
            load.assert_called_once()
        with db.db() as c:
            c.execute("UPDATE papers SET embedding=NULL")
        self.assertEqual(self.mode(), "empty")
        self.assertEqual(rank.score_all(), ({}, "empty"))

    def test_cache_survives_unrelated_writes_and_returns_independent_maps(self):
        pipeline.add_seeds(["a"])
        with patch.object(rank, "_compute", wraps=rank._compute) as compute:
            first, _ = rank.score_all()
            first.clear()
            db.init()
            with db.db() as c:
                c.execute("UPDATE papers SET hl='-',later='today',journal='Journal' WHERE id='b'")
                c.execute("INSERT INTO digest_sent(paper_id) VALUES('b')")
                c.execute("UPDATE papers SET embedding=embedding")
                c.execute("UPDATE seeds SET ts='2026-01-01'")
            with db.db() as c:
                c.execute("DELETE FROM seeds")
                c.rollback()
            scores, _ = rank.digest_scores()
            self.assertGreater(scores["a"], scores["b"])
            self.assertEqual(rank.score_all()[0], scores)
            compute.assert_called_once()

    def test_other_connections_votes_seeds_and_embedding_replacements(self):
        pipeline.add_seeds(["a"])
        self.assertEqual(rank.score_all()[0]["b"], 0)
        # A separate writer, like the daily task, does not call any Python cache hook.
        external = sqlite3.connect(db.DB_PATH)
        self.addCleanup(external.close)
        with external:
            external.execute("UPDATE papers SET embedding=? WHERE id='c'", (self.x,))
        self.assertEqual(rank.score_all()[0]["c"], 100)
        with external:
            external.execute("UPDATE papers SET embedding=? WHERE id='c'", (self.y,))
        self.assertEqual(rank.score_all()[0]["c"], 0)
        with external:
            external.execute("INSERT INTO papers(id,embedding) VALUES('d',?)", (self.x,))
        self.assertIn("d", rank.score_all()[0])
        with external:
            external.execute("DELETE FROM papers WHERE id='d'")
            external.execute("UPDATE seeds SET paper_id='b'")
        scores, _ = rank.score_all()
        self.assertNotIn("d", scores)
        self.assertGreater(scores["b"], scores["a"])
        pipeline.set_votes(["b"], -1)
        self.assertEqual(rank.score_all()[1], "no seeds")
        pipeline.set_votes(["b"], 1)
        self.assertEqual(rank.score_all()[1], "similarity")
        with external:
            external.execute("DELETE FROM votes")
            external.execute("DELETE FROM seeds")
        self.assertEqual(rank.score_all()[1], "no seeds")

    def test_csv_edit_and_restore_with_same_number_of_votes(self):
        stores = (feedback.Store("seeds.csv", "seeds"), feedback.Store("feedback.csv", "feedback"))
        with patch.object(feedback, "STORES", stores):
            with db.db() as c:
                c.execute("UPDATE papers SET id='doi:10.1/test' WHERE id='a'")
            pipeline.set_votes(["doi:10.1/test"], 1)
            original = rank.score_all()
            snapshot = local_backup.weekly()
            stores[1].file.write_text("label,id,title\n-1,doi:10.1/test,Test\n", encoding="utf-8")
            feedback.sync_all()
            self.assertEqual(rank.score_all()[1], "no seeds")
            local_backup.restore(snapshot.name)
            self.assertEqual(rank.score_all(), original)

    def test_concurrent_requests_share_one_computation(self):
        pipeline.add_seeds(["a"])
        with patch.object(rank, "_compute", wraps=rank._compute) as compute:
            with ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda _: rank.score_all(), range(8)))
            self.assertTrue(all(result == results[0] for result in results))
            compute.assert_called_once()

    def test_write_during_fit_invalidates_the_next_read(self):
        pipeline.add_seeds(["a"])
        started = threading.Event()
        resume = threading.Event()
        compute = rank._compute

        def delayed(*args):
            started.set()
            self.assertTrue(resume.wait(10))
            return compute(*args)

        with patch.object(rank, "_compute", side_effect=delayed):
            with ThreadPoolExecutor(max_workers=1) as pool:
                first = pool.submit(rank.score_all)
                try:
                    self.assertTrue(started.wait(10))
                    pipeline.set_votes(["a"], -1)
                finally:
                    resume.set()
                self.assertEqual(first.result()[1], "similarity")
        self.assertEqual(rank.score_all()[1], "no seeds")
