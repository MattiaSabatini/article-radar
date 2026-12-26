"""Undo the latest vote, including its original ordering and delayed CSV export."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import app
import db
import feedback
import pipeline
import rank


class VoteUndoTests(unittest.TestCase):
    pid = "doi:10.1234/abc"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = patch.object(db, "DB_PATH", Path(tmp.name) / "papers.db")
        path.start()
        self.addCleanup(path.stop)
        db.init()
        self.store = feedback.Store("feedback.csv", "feedback")
        for stub in (patch.object(feedback, "FEEDBACK", self.store),
                     patch.object(feedback, "STORES", (self.store,)),
                     patch.object(feedback, "_last_vote", None)):
            stub.start()
            self.addCleanup(stub.stop)
        self.addCleanup(self.store.flush)
        self.client = app.app.test_client()
        with db.db() as c:
            c.executemany("INSERT INTO papers(id,title,embedding) VALUES(?,?,?)",
                          [(pid, pid, np.array(vec, dtype=np.float32).tobytes()) for pid, vec in
                           [(self.pid, [1, 0]), ("2601.01234", [0, 1]), ("2601.02345", [.8, .6])]])
            c.execute("INSERT INTO bookmarks VALUES(?)", (self.pid,))

    def vote(self, label, pid=pid):
        response = self.client.post("/api/vote", json={"id": pid, "label": label})
        self.assertEqual(response.status_code, 200)
        return response.get_json()

    def undo(self, change, expected=200):
        result = self.client.post("/api/vote/undo", json={"token": change["undo"]})
        self.assertEqual(result.status_code, expected)

    def votes(self):
        with db.db() as c:
            return [tuple(row) for row in c.execute("SELECT rowid,paper_id,label,ts FROM votes ORDER BY rowid")]

    def test_new_vote_undo_restores_ranking_and_csv_after_export(self):
        original = rank.score_all()
        change = self.vote(1)
        self.assertEqual(change["previous"], 0)
        self.assertEqual(change["undo_ms"], 5000)
        self.assertEqual(rank.score_all()[1], "similarity")
        self.store.flush()
        self.assertEqual(self.store._read(), {self.pid: 1})
        self.undo(change)
        self.store.flush()
        self.assertEqual(self.store._read(), {})
        self.assertEqual(self.votes(), [])
        self.assertEqual(rank.score_all(), original)
        self.undo(change, 409)
        with db.db() as c:
            self.assertEqual(c.execute("SELECT paper_id FROM bookmarks").fetchone()[0], self.pid)

    def test_flip_and_remove_restore_exact_vote_row_with_ties(self):
        with db.db() as c:
            c.executemany("INSERT INTO votes(paper_id,label,ts) VALUES(?,-1,'2026-03-01 10:11:12')",
                          [("2601.01234",), (self.pid,), ("2601.02345",)])
        before = self.votes()
        for label in (1, 0):
            change = self.vote(label)
            self.assertEqual(change["previous"], -1)
            self.assertNotEqual(self.votes(), before)
            self.undo(change)
            self.assertEqual(self.votes(), before)
        self.store.flush()
        self.assertEqual(self.store._read()[self.pid], -1)

    def test_only_latest_vote_can_be_undone(self):
        first = self.vote(1)
        second = self.vote(-1, "2601.01234")
        self.undo(first, 409)
        self.undo(second)
        self.store.flush()
        self.assertEqual(self.store._read(), {self.pid: 1})
        self.assertEqual(len(self.votes()), 1)

    def test_timeout_and_another_writer_cannot_undo_newer_feedback(self):
        with patch.object(feedback, "time") as clock:
            clock.monotonic.return_value = 10
            change = self.vote(-1)
            clock.monotonic.return_value = 15
            self.undo(change, 409)
        self.assertEqual(self.votes()[0][2], -1)
        change = self.vote(1)
        pipeline.set_votes([self.pid], -1)
        self.undo(change, 409)
        self.assertEqual(self.votes()[0][2], -1)

    def test_noop_and_invalid_requests_do_not_replace_last_change(self):
        change = self.vote(-1)
        self.assertIsNone(self.vote(-1)["undo"])
        for bad in (None, {}, {"token": 1}, {"token": ""}):
            self.assertEqual(self.client.post("/api/vote/undo", json=bad).status_code, 400)
        self.assertEqual(self.client.post("/api/vote", json={"id": self.pid, "label": 3}).status_code, 400)
        self.undo(change)
        self.assertEqual(self.votes(), [])
