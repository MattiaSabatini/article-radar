"""Both versions of a paper should be reachable without another lookup."""
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import numpy as np

import app
import db
import feedback
import pipeline


class VersionLinksTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for stub in (patch.object(db, "DB_PATH", Path(tmp.name) / "papers.db"),
                     patch.object(app, "load_config", return_value=dict(app.DEFAULT_CONFIG, hide_below_score=0)),
                     patch.object(feedback, "sync_all", return_value={}),
                     patch("socket.socket.connect", side_effect=AssertionError("unexpected network request"))):
            stub.start()
            self.addCleanup(stub.stop)
        db.init()
        self.client = app.app.test_client()
        self.preprint = dict(id="2610.12345", title="A test paper on light and matter", authors="A.",
                             abstract="Text", published=datetime.now(timezone.utc).isoformat(),
                             categories="quant-ph", url="https://arxiv.org/abs/2610.12345v2")
        self.journal = dict(self.preprint, source="journal", id="doi:10.1234/abc", doi="10.1234/abc",
                            arxiv_id=self.preprint["id"], journal="Journal A", url="https://doi.org/10.1234/abc")
        self.links = {"arxiv": "https://arxiv.org/abs/2610.12345", "journal": self.journal["url"]}

    def papers(self, view):
        res = self.client.get("/api/papers", query_string={"view": view})
        self.assertEqual(res.status_code, 200)
        return res.get_json()["papers"]

    def test_journal_first_or_preprint_first_keeps_title_link_and_single_record(self):
        for first, second in [(self.journal, self.preprint), (self.preprint, self.journal)]:
            with self.subTest(first=first["id"]):
                with db.db() as c:
                    c.execute("DELETE FROM papers")
                pipeline.save_papers([first])
                pipeline.save_papers([second])
                paper, = self.papers("archive")
                self.assertEqual(paper["versions"], self.links)
                self.assertEqual(paper["url"], first["url"])
                self.assertEqual(paper["id"], first["id"])

    def test_preprint_primary_key_and_legacy_id_with_doi_punctuation(self):
        with db.db() as c:
            c.execute("INSERT INTO papers(id,source,doi) VALUES('quant-ph/9901234','arxiv','10.1234/a?b#c')")
        paper, = self.papers("archive")
        self.assertEqual(paper["versions"], {"arxiv": "https://arxiv.org/abs/quant-ph/9901234",
                                             "journal": "https://doi.org/10.1234/a%3Fb%23c"})

    def test_all_tabs_and_similar_results_keep_both_links(self):
        pipeline.save_papers([self.journal, dict(self.preprint, id="2610.54321", title="Another work")])
        pid = self.journal["id"]
        with db.db() as c:
            c.execute("UPDATE papers SET embedding=?", (np.array([1., 0.], dtype=np.float32).tobytes(),))
            c.execute("INSERT INTO bookmarks VALUES(?)", (pid,))
        def check(view):
            records = {p["id"]: p for p in self.papers(view)}
            self.assertEqual(records[pid]["versions"], self.links)
        check("new")
        check("saved")
        with db.db() as c:
            c.execute("UPDATE papers SET later=added WHERE id=?", (pid,))
        check("unvoted")
        pipeline.set_votes([pid], 1)
        check("liked")
        pipeline.set_votes([pid], -1)
        check("disliked")
        pipeline.add_seeds([pid])
        check("seeds")
        related, = self.client.get("/api/similar?id=2610.54321").get_json()["papers"]
        self.assertEqual(related["versions"], self.links)
        self.assertEqual(related["url"], self.journal["url"])

    def test_only_offer_pairs_for_two_distinct_versions(self):
        fields = dict(self.journal, id="oa:W123", doi=None)
        publisher = "https://publisher.example/article/123"
        self.assertEqual(app.version_links(dict(fields, url=publisher))["journal"], publisher)
        for paper in (dict(self.journal, arxiv_id=None), dict(self.journal, arxiv_id="invalid"),
                      dict(self.journal, doi="10.48550/arXiv.2610.12345"),
                      dict(fields, url=""), dict(fields, url="https://arxiv.org/abs/2610.12345"),
                      dict(fields, url="javascript:void(0)"), dict(fields, url="https://[bad")):
            with self.subTest(paper=paper):
                self.assertIsNone(app.version_links(paper))
        pipeline.save_papers([self.preprint])
        paper, = self.papers("archive")
        self.assertIsNone(paper["versions"])
        self.assertEqual(paper["url"], self.preprint["url"])
