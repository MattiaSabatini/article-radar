"""Local paper-to-paper search, using a temporary archive."""
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import app
import db
import feedback
import rank


def vector(x, y):
    return np.array([x, y], dtype=np.float32).tobytes()


class SimilarTests(unittest.TestCase):
    source = "doi:10.000/example?x=1&y=2+3"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = patch.object(db, "DB_PATH", Path(tmp.name) / "papers.db")
        path.start()
        self.addCleanup(path.stop)
        db.init()
        self.client = app.app.test_client()

    def insert(self, pairs):
        with db.db() as c:
            c.executemany("INSERT INTO papers(id,embedding) VALUES(?,?)", pairs)

    def search(self, pid=source):
        response = self.client.get("/api/similar", query_string={"id": pid})
        self.assertEqual(response.status_code, 200)
        return response.get_json()["papers"]

    def test_entire_archive_by_cosine_no_feedback_or_scoring(self):
        self.insert([(self.source, vector(2, 0)), ("liked", vector(30, 40)),
                     ("old", vector(4, 3)), ("seed", vector(1, 0)),
                     ("other", vector(-1, 0)), ("pending", None), ("zero", vector(0, 0))])
        with db.db() as c:
            c.execute("UPDATE papers SET journal='Older journal', published='2010-01-02', "
                      "title='Old paper', url='https://example.org/old' WHERE id='old'")
            c.execute("INSERT INTO seeds(paper_id) VALUES('seed')")
            c.execute("INSERT INTO votes(paper_id,label) VALUES('liked',1),('old',-1)")
            revision = db.ranking_revision(c)
        with patch.object(feedback, "sync_all") as sync, patch.object(rank, "score") as score:
            papers = self.search()
            sync.assert_not_called()
            score.assert_not_called()
        self.assertEqual([p["id"] for p in papers], ["seed", "old", "liked", "other"])
        np.testing.assert_allclose([p["similarity"] for p in papers], [1, .8, .6, -1])
        self.assertEqual(papers[1]["title"], "Old paper")
        self.assertEqual(papers[1]["url"], "https://example.org/old")
        self.assertNotIn("score", papers[1])
        with db.db() as c:
            self.assertEqual(revision, db.ranking_revision(c))

    def test_limit_with_ties_and_no_self_match(self):
        self.insert([(self.source, vector(1, 0))] + [(str(i), vector(0, 1)) for i in range(20)]
                    + [("nearest", vector(1, 0))])
        expected = ["nearest"] + [str(i) for i in range(9)]
        for _ in range(2):
            self.assertEqual([p["id"] for p in self.search()], expected)

    def test_absent_or_pending_and_empty_results(self):
        self.assertEqual(self.client.get("/api/similar").status_code, 400)
        self.assertEqual(self.client.get("/api/similar?id=unknown").status_code, 404)
        self.insert([("pending", None), ("zero", vector(0, 0)), (self.source, vector(1, 0))])
        for pid in ("pending", "zero"):
            result = self.client.get("/api/similar", query_string={"id": pid}).get_json()
            self.assertTrue(result["message"])
            self.assertEqual(result["papers"], [])
        self.assertEqual(self.search(), [])

    def test_reuses_rank_matrix_and_follows_external_changes(self):
        self.insert([(self.source, vector(1, 0)), ("b", vector(0, 1)), ("c", None)])
        with db.db() as c:
            c.execute("INSERT INTO seeds(paper_id) VALUES('b')")
        with patch.object(rank, "load_embeddings", wraps=rank.load_embeddings) as load:
            before = rank.score_all()
            self.assertEqual(self.search()[0]["similarity"], 0)
            self.assertEqual(self.search("b")[0]["id"], self.source)
            self.assertEqual(rank.score_all(), before)
            load.assert_called_once()
            writer = sqlite3.connect(db.DB_PATH)
            self.addCleanup(writer.close)
            with writer:
                writer.execute("UPDATE papers SET embedding=? WHERE id='c'", (vector(1, 0),))
            self.assertEqual(self.search()[0]["id"], "c")
            with writer:
                writer.execute("DELETE FROM papers WHERE id='c'")
                writer.execute("UPDATE papers SET embedding=? WHERE id='b'", (vector(-1, 0),))
            self.assertEqual(self.search()[0]["similarity"], -1)
            self.assertEqual(load.call_count, 3)
