"""New and Unvoted before and after the first usable positive example."""
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

import app
import db
import digest
import feedback
import pipeline


class FirstUseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = dict(app.DEFAULT_CONFIG, setup_done=True)
        for stub in (patch.object(db, "DB_PATH", Path(tmp.name) / "papers.db"),
                     patch.object(app, "load_config", return_value=self.cfg),
                     patch.object(feedback, "sync_all", return_value={}),
                     patch.object(feedback.FEEDBACK, "export_soon")):
            stub.start()
            self.addCleanup(stub.stop)
        db.init()
        self.client = app.app.test_client()
        self.now = datetime.now(timezone.utc)

    def add(self, pid, vector=(1, 0), age=0):
        stamp = (self.now - timedelta(days=age)).isoformat()
        blob = np.array(vector, dtype=np.float32).tobytes() if vector else None
        with db.db() as c:
            c.execute("INSERT INTO papers(id,title,added,published,embedding) VALUES(?,?,?,?,?)",
                      (pid, pid, stamp, stamp, blob))

    def check_tabs(self, new, unvoted, personalized):
        for view, expected in (("new", new), ("unvoted", unvoted)):
            result = self.client.get("/api/papers", query_string={"view": view}).get_json()
            self.assertIs(result["personalized"], personalized)
            self.assertEqual(result["total"], len(expected))
            self.assertCountEqual([p["id"] for p in result["papers"]], expected)

    def test_first_arrival_appears_in_new_without_lowering_digest_threshold(self):
        self.add("first")
        self.check_tabs(["first"], [], False)
        self.assertEqual(self.cfg["hide_below_score"], 5)
        self.assertEqual(digest.pick_papers(self.cfg, self.now), ([], 0))

    def test_negative_only_keeps_new_open_and_respects_age_and_manual_deferral(self):
        for pid in ("recent", "deferred", "discarded"):
            self.add(pid)
        self.add("old", age=3)
        self.add("pending", vector=None)
        self.client.post("/api/vote", json={"id": "discarded", "label": -1})
        self.client.post("/api/later", json={"id": "deferred"})
        self.check_tabs(["recent"], ["old", "deferred"], False)

    def test_first_like_enables_custom_threshold_and_removing_it_restores_new(self):
        self.cfg["hide_below_score"] = 90
        self.add("like")
        self.add("near", (.8, .6))
        self.add("far", (0, 1))
        self.check_tabs(["like", "near", "far"], [], False)
        self.client.post("/api/vote", json={"id": "like", "label": 1})
        self.check_tabs([], ["near", "far"], True)
        self.assertEqual(self.cfg["hide_below_score"], 90)
        self.client.post("/api/vote", json={"id": "like", "label": 0})
        self.check_tabs(["like", "near", "far"], [], False)

    def test_seed_needs_a_vector_and_zero_threshold_still_works(self):
        self.add("seed", vector=None)
        self.add("near", (.8, .6))
        self.add("far", (0, 1))
        pipeline.add_seeds(["seed"])
        self.check_tabs(["near", "far"], [], False)
        with db.db() as c:
            c.execute("UPDATE papers SET embedding=? WHERE id='seed'",
                      (np.array([1, 0], dtype=np.float32).tobytes(),))
        self.check_tabs(["near"], ["far"], True)
        self.cfg["hide_below_score"] = 0
        self.check_tabs(["near", "far"], [], True)
