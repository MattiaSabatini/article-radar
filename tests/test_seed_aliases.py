"""Use the stored journal paper for its arXiv seed in the UI and CSV imports."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

import app
import db
import feedback
import fetch
import pipeline
import rank


class SeedAliasTests(unittest.TestCase):
    aid = "2610.12345"
    doi = "doi:10.1234/abc"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.stub(db, "DB_PATH", Path(tmp.name) / "papers.db")
        db.init()
        self.stub(feedback, "SEEDS", feedback.Store("seeds.csv", "seeds"))
        self.stub(feedback, "FEEDBACK", feedback.Store("feedback.csv", "feedback"))
        self.stub(feedback, "STORES", (feedback.SEEDS, feedback.FEEDBACK))
        self.stub(app, "load_config", lambda: dict(app.DEFAULT_CONFIG, setup_done=True))
        self.stub(app, "status", {})
        self.download = self.stub(fetch, "by_ids")
        self.encode = self.stub(pipeline.embed, "encode")
        self.encode.side_effect = lambda texts, model: np.tile([[1., 0.]], (len(texts), 1)).astype(np.float32)
        self.preprint = dict(id=self.aid, title="Example article about a quantum system", authors="A.",
                             abstract="Text", published="2026-10-12", categories="quant-ph",
                             url="https://arxiv.org/abs/" + self.aid)
        self.journal = dict(self.preprint, id=self.doi, doi=self.doi[4:], source="journal",
                            journal="Journal", url="https://doi.org/" + self.doi[4:])

    def stub(self, obj, key, *args):
        stub = patch.object(obj, key, *args)
        self.addCleanup(stub.stop)
        return stub.start()

    def archive(self, **fields):
        pipeline.save_papers([dict(self.journal, **fields)])
        pipeline.embed_missing("fake")
        self.encode.reset_mock()

    def seeds(self):
        with db.db() as c:
            return {r[0] for r in c.execute("SELECT paper_id FROM seeds")}

    def test_title_match_uses_existing_vector_and_seed_survives_csv_reload(self):
        self.archive()
        self.assertEqual(rank.score_all()[1], "no seeds")
        self.download.return_value = [dict(self.preprint, title=self.preprint["title"].upper() + "!")]
        app.job_seed([self.aid])
        self.assertEqual(self.seeds(), {self.doi})
        self.assertEqual(rank.score_all()[1], "similarity")
        self.assertEqual(feedback.SEEDS._read(), {self.doi: 1})
        self.assertEqual(feedback.Store("seeds.csv", "seeds").sync(), {})
        papers = app.app.test_client().get("/api/papers?view=seeds").get_json()
        self.assertEqual([p["id"] for p in papers["papers"]], [self.doi])
        self.assertEqual(app.app.test_client().get("/api/papers?view=archive").get_json()["total"], 1)
        self.assertEqual(pipeline.cached_seeds([self.aid]), {self.aid})
        app.job_seed([self.aid])
        self.assertEqual(self.download.call_count, 1)
        self.assertIn("Added 0 new seeds", app.status["message"])
        self.encode.assert_not_called()

    def test_cached_arxiv_link_skips_network_and_keeps_votes_and_bookmarks(self):
        self.archive(arxiv_id=self.aid, title="A different title after publication")
        pipeline.set_votes([self.doi], 1)
        with db.db() as c:
            c.execute("INSERT INTO bookmarks VALUES(?)", (self.doi,))
        self.stub(app, "start_job", lambda fn: (fn(), True)[1])
        response = app.app.test_client().post("/api/seed", json={"text": self.preprint["url"] + "v3"})
        self.assertTrue(response.get_json()["started"])
        self.assertEqual(self.seeds(), {self.doi})
        self.download.assert_not_called()
        self.encode.assert_not_called()
        self.assertEqual(pipeline.save_papers([self.preprint]), 0)
        with db.db() as c:
            self.assertEqual(c.execute("SELECT label FROM votes JOIN bookmarks USING(paper_id) "
                                       "WHERE paper_id=?", (self.doi,)).fetchone()[0], 1)

    def test_csv_import_by_title_then_by_known_arxiv_link(self):
        self.archive()
        feedback.SEEDS.file.write_text("id,title\n" + self.preprint["url"] + ",Example\n")
        unknown = feedback.sync_all()
        self.assertEqual(unknown, {"seeds": {self.aid: 1}})
        self.download.return_value = [self.preprint]
        app.job_import(unknown)
        self.assertEqual(self.seeds(), {self.doi})
        self.assertEqual(feedback.SEEDS._read(), {self.doi: 1})
        with db.db() as c:
            c.execute("DELETE FROM seeds")
        feedback.SEEDS.file.write_text("id,title\n" + self.aid + ",Example\n" + self.doi + ",Same\n")
        self.assertEqual(feedback.Store("seeds.csv", "seeds").sync(), {})
        self.assertEqual(self.seeds(), {self.doi})
        self.encode.assert_not_called()

    def test_partial_download_keeps_cached_and_received_papers_only(self):
        self.archive(arxiv_id=self.aid)
        other, absent = "2610.12346", "2610.12347"
        self.download.side_effect = fetch.ArxivIncomplete([dict(self.preprint, id=other)], OSError("offline"))
        app.job_seed([self.aid, other, absent])
        self.assertEqual(self.download.call_args.args[0], [other, absent])
        self.assertEqual(self.seeds(), {self.doi, other})  # same title, distinct arXiv IDs
        self.assertIn(absent, app.status["message"])
        self.assertNotIn(self.aid, app.status["message"])
        self.assertEqual(pipeline.add_seeds([absent]), 0)

    def test_same_batch_preserves_metadata_in_both_orders(self):
        journal = dict(self.journal, arxiv_id=self.aid, title="Journal title after review")
        for first, second in [(self.preprint, journal), (journal, self.preprint)]:
            with self.subTest(first=first["id"]), db.db() as c:
                c.execute("DELETE FROM papers")
                c.commit()
                self.assertEqual(pipeline.save_papers([dict(first, abstract=""), second]), 1)
                papers = c.execute("SELECT id,doi,abstract,journal FROM papers").fetchall()
                self.assertEqual([tuple(p) for p in papers], [(first["id"], self.doi[4:], "Text", "Journal")])

    def test_late_arxiv_link_and_separate_papers_with_the_same_title(self):
        self.archive()
        self.assertEqual(pipeline.save_papers([dict(self.journal, arxiv_id=self.aid)]), 0)
        self.assertEqual(pipeline.cached_seeds([self.aid]), {self.aid})
        other = dict(self.preprint, id="2610.12346")
        self.assertEqual(pipeline.save_papers([other]), 1)
        self.assertEqual(pipeline.add_seeds([self.aid, other["id"]]), 2)
        self.assertEqual(self.seeds(), {self.doi, other["id"]})
