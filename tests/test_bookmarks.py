"""Read later uses the local archive without training the ranking or casting a vote."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

import app
import db
import digest
import feedback
import rank


class BookmarkTests(unittest.TestCase):
    pid = "doi:10.1/test?a=1&b=2+3"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.cfg = dict(app.DEFAULT_CONFIG, hide_below_score=0, digest_min_score=0, new_days=1)
        for stub in (patch.object(db, "DB_PATH", Path(tmp.name) / "papers.db"),
                     patch.object(app, "load_config", return_value=self.cfg),
                     patch.object(feedback, "sync_all", return_value={}),
                     patch.object(feedback.FEEDBACK, "export_soon")):
            stub.start()
            self.addCleanup(stub.stop)
        db.init()
        self.now = datetime.now(timezone.utc)
        stamp = self.now.isoformat()
        with db.db() as c:
            c.executemany("INSERT INTO papers(id,title,abstract,authors,published,added,embedding) "
                          "VALUES(?,?,?,?,?,?,?)", [
                              (pid, pid, "Abstract", "A. Author", stamp, stamp,
                               np.array([1, i], dtype=np.float32).tobytes())
                              for i, pid in enumerate(["seed", self.pid, "old", "like", "discard"])])
            c.execute("INSERT INTO seeds(paper_id) VALUES('seed')")
            c.execute("INSERT INTO votes(paper_id,label) VALUES('like',1),('discard',-1)")
            c.execute("UPDATE papers SET journal='Journal', abstract='Special term', later=added WHERE id='old'")
        self.client = app.app.test_client()

    def change(self, pid, saved=True):
        res = self.client.post("/api/bookmark", json={"id": pid, "saved": saved})
        self.assertEqual(res.status_code, 200)
        self.assertIs(res.get_json()["saved"], saved)

    def page(self, view="saved", shown=None, **args):
        params = dict(view=view, **args)
        if shown is None:
            res = self.client.get("/api/papers", query_string=params)
        else:
            res = self.client.post("/api/papers", query_string=params, json={"shown": shown})
        self.assertEqual(res.status_code, 200)
        return res.get_json()

    def test_saves_are_independent_of_votes_deferral_digest_and_ranking(self):
        before = rank.score_all()
        picks = digest.pick_papers(self.cfg, self.now)
        self.assertEqual([p["id"] for p in picks[0]], [self.pid])
        with db.db() as c:
            revision = db.ranking_revision(c)
        self.change(self.pid)
        self.change(self.pid)
        feedback.sync_all.assert_not_called()
        feedback.FEEDBACK.export_soon.assert_not_called()
        self.assertTrue(self.page("new")["papers"][0]["saved"])
        self.assertEqual(self.page()["total"], 1)
        self.assertEqual(digest.pick_papers(self.cfg, self.now), picks)
        self.change(self.pid, False)
        self.change(self.pid, False)
        self.assertFalse(self.page("new")["papers"][0]["saved"])
        self.assertEqual(self.page()["total"], 0)
        self.assertEqual(rank.score_all(), before)
        with db.db() as c:
            self.assertEqual(db.ranking_revision(c), revision)
            self.assertIsNone(c.execute("SELECT later FROM papers WHERE id=?", (self.pid,)).fetchone()[0])

    def test_state_on_every_tab_and_in_similar_papers_survives_restart_and_votes(self):
        for view, pid in [("new", self.pid), ("unvoted", "old"), ("liked", "like"),
                          ("disliked", "discard"), ("seeds", "seed")]:
            self.change(pid)
            self.assertTrue(self.page(view)["papers"][0]["saved"])
        db.init()
        self.assertTrue(all(p["saved"] for p in self.page("archive")["papers"]))
        related = self.client.get("/api/similar", query_string={"id": self.pid}).get_json()["papers"]
        self.assertEqual(len(related), 4)
        self.assertTrue(all(p["saved"] for p in related))
        self.client.post("/api/vote", json={"id": self.pid, "label": 1})
        saved = {p["id"]: p for p in self.page()["papers"]}
        self.assertEqual(saved[self.pid]["vote"], 1)
        self.assertEqual(saved["discard"]["vote"], -1)
        self.assertTrue(saved["seed"]["seed"])
        self.change(self.pid, False)
        self.assertEqual(self.page("liked", q=self.pid)["total"], 1)
        self.change("old", False)
        self.assertEqual(self.page("unvoted")["total"], 1)

    def test_save_order_search_filters_and_paging_after_removal(self):
        for pid in ["old", "like", "discard", self.pid, "old"]:
            self.change(pid)
        self.assertEqual(self.page(sort="date")["papers"][0]["id"], self.pid)
        self.assertEqual(self.page(sort="date_asc")["papers"][0]["id"], "old")
        self.assertEqual(self.page(journal="__arxiv__")["total"], 3)
        self.assertEqual(self.page(journal="Journal", q="special term")["papers"][0]["id"], "old")
        with patch.object(app, "PAGE_SIZE", 2):
            first = self.page(sort="score")
            self.assertTrue(first["has_more"])
            a, b = [p["id"] for p in first["papers"]]
            self.change(a, False)
            end = self.page(shown=[b], sort="score_asc")
            self.assertFalse(end["has_more"])
            self.assertEqual(end["total"], 3)
            self.assertEqual({a, b, *(p["id"] for p in end["papers"])}, {"old", "like", "discard", self.pid})

    def test_rejects_bad_requests_without_changing_the_list(self):
        self.change(self.pid)
        for bad in ([], {}, {"id": self.pid, "saved": 0}, {"id": " ", "saved": True},
                    {"id": ["bad"], "saved": False}):
            self.assertEqual(self.client.post("/api/bookmark", json=bad).status_code, 400)
        response = self.client.post("/api/bookmark", json={"id": "missing", "saved": True})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(self.page()["total"], 1)
