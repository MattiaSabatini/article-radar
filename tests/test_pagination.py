"""Ranked lists stay in order as votes, bookmarks and the archive change."""
import tempfile
import unittest
from collections import OrderedDict
from contextlib import ExitStack
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import app
import db
import feedback
import rank


class PaginationTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(db, "DB_PATH", root / "papers.db"))
        seeds = feedback.Store("seeds.csv", "seeds")
        votes = feedback.Store("feedback.csv", "feedback")
        stack.enter_context(patch.multiple(feedback, SEEDS=seeds, FEEDBACK=votes,
                                           STORES=(seeds, votes), _last_vote=None))
        stack.enter_context(patch.object(feedback, "sync_all", return_value={}))
        stack.enter_context(patch.object(votes, "export_soon"))
        stack.enter_context(patch.multiple(app, PAGE_SIZE=2, _snapshots=OrderedDict()))
        stack.enter_context(patch.object(app, "load_config", return_value=dict(app.DEFAULT_CONFIG)))
        self.scores = {str(i): 90 - i for i in range(7)}
        self.rank = stack.enter_context(patch.object(rank, "score_all", return_value=(self.scores, "classifier")))
        db.init()
        self.client = app.app.test_client()
        self.now = datetime.now(timezone.utc)
        self.insert(range(7))

    def insert(self, ids):
        with db.db() as c:
            c.executemany("INSERT INTO papers(id,title,abstract,published,added,journal,embedding) "
                          "VALUES(?,?,?,?,?,?,?)", [
                              (str(i), f"Paper {i}", "Space", (self.now - timedelta(minutes=i)).isoformat(),
                               self.now.isoformat(), "A" if i % 2 == 0 else None, b"vector") for i in ids])

    def page(self, prev=None, view="new", status=200, **args):
        if prev is not None:
            args.update(snapshot=prev["snapshot"], offset=prev["next_offset"])
        response = self.client.get("/api/papers", query_string=dict(view=view, **args))
        self.assertEqual(response.status_code, status)
        return response.get_json()

    @staticmethod
    def ids(page):
        return [p["id"] for p in page["papers"]]

    def vote(self, pid, label):
        result = self.client.post("/api/vote", json={"id": pid, "label": label}).get_json()
        self.assertTrue(result["ok"])
        return result

    def test_new_skips_unavailable_papers_and_keeps_original_scores(self):
        with patch.object(app, "pack", wraps=app.pack) as pack:
            first = self.page()
            self.assertEqual(len(pack.call_args.args[0]), 2)
        self.assertEqual(self.ids(first), ["0", "1"])
        self.vote("0", -1)
        self.vote("2", 1)
        self.client.post("/api/later", json={"id": "3"})
        with db.db() as c:
            c.execute("INSERT INTO seeds(paper_id) VALUES('4')")
        self.scores.update({"5": 0, "6": 100})
        self.insert([7])
        self.scores["7"] = 99
        last = self.page(first)
        self.assertEqual(self.ids(last), ["5", "6"])
        self.assertEqual([p["score"] for p in last["papers"]], [85, 84])
        self.assertFalse(last["has_more"])
        self.assertEqual(last["next_offset"], 7)
        self.rank.assert_called_once()
        self.assertEqual(self.ids(self.page()), ["6", "7"])

    def test_unvoted_continues_across_vote_and_undo(self):
        with db.db() as c:
            c.execute("UPDATE papers SET added='2019-01-01'")
        first = self.page(view="unvoted")
        self.vote("0", 1)
        self.scores.update({str(i): i for i in range(7)})
        second = self.page(first, view="unvoted")
        change = self.vote("3", -1)
        undo = self.client.post("/api/vote/undo", json={"token": change["undo"]})
        self.assertEqual(undo.status_code, 200)
        third = self.page(second, view="unvoted")
        last = self.page(third, view="unvoted")
        self.assertEqual([i for page in [first, second, third, last] for i in self.ids(page)], list("0123456"))
        self.rank.assert_called_once()
        self.assertEqual(self.ids(self.page(view="unvoted")), ["6", "5"])

    def test_first_like_does_not_change_open_list(self):
        self.rank.return_value = (dict.fromkeys(self.scores, 0), "no seeds")
        first = self.page()
        self.vote("0", 1)
        self.rank.return_value = ({"6": 97}, "similarity")
        second = self.page(first)
        self.assertFalse(second["personalized"])
        self.assertEqual(self.ids(second), ["2", "3"])
        self.assertEqual(self.ids(self.page()), ["6"])

    def test_archive_independent_queries_live_flags_and_retry(self):
        first = self.page(view="archive")
        args = dict(view="archive", sort="date_asc", journal="A", q="space")
        other = self.page(**args)
        self.vote("2", 1)
        self.client.post("/api/bookmark", json={"id": "2", "saved": True})
        self.scores["2"] = 0
        second = self.page(first, view="archive")
        self.assertEqual(self.ids(second), ["2", "3"])
        self.assertEqual(second["papers"][0]["vote"], 1)
        self.assertTrue(second["papers"][0]["saved"])
        self.assertEqual(second["papers"][0]["score"], 88)
        self.assertEqual(self.ids(other), ["6", "4"])
        self.assertEqual(self.ids(self.page(other, **args)), ["2", "0"])
        self.assertEqual(self.page(first, view="archive"), second)
        self.assertEqual(self.rank.call_count, 2)

    def test_bookmarks_and_discarded_recheck_membership(self):
        with db.db() as c:
            c.execute("INSERT INTO bookmarks SELECT id FROM papers")
            c.execute("INSERT INTO votes(paper_id,label) SELECT id,-1 FROM papers")
        saved = self.page(view="saved")
        discarded = self.page(view="disliked")
        self.client.post("/api/bookmark", json={"id": "2", "saved": False})
        self.vote("3", 1)
        self.scores.update({str(i): i for i in range(7)})
        self.assertEqual(self.ids(self.page(saved, view="saved")), ["3", "4"])
        self.assertEqual(self.ids(self.page(discarded, view="disliked")), ["2", "4"])
        self.assertEqual(self.rank.call_count, 2)

    def test_expired_or_mismatched_list_never_mixes_rankings(self):
        with patch.object(app, "MAX_SNAPSHOTS", 2):
            first = self.page()
            second = self.page()
            for args in (dict(view="archive"), dict(journal="A"), dict(q="term"), dict(sort="date")):
                self.assertIn("error", self.page(first, status=410, **args))
            self.page(first)
            self.page()
            self.page(second, status=410)
            self.assertEqual(self.ids(self.page(first)), ["2", "3"])

    def test_empty_final_page_terminates_after_external_changes(self):
        first = self.page()
        with db.db() as c:
            c.execute("DELETE FROM papers WHERE id NOT IN ('0','1')")
        last = self.page(first)
        self.assertEqual(self.ids(last), [])
        self.assertFalse(last["has_more"])
        self.assertEqual(last["next_offset"], last["total"])
