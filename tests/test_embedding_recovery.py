"""Offline recovery uses synthetic papers, a disposable backup and no network."""
import sys
import tempfile
import unittest
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np

import app
import db
import embed
import fetch
import fetch_now
import local_backup
import pipeline
import rank
import scheduler


class OfflineRecoveryTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        stack.enter_context(patch.object(db, "DB_PATH", self.root / "papers.db"))
        stack.enter_context(patch.multiple(rank, _cache=None, _vectors=None))
        stack.enter_context(patch.multiple(embed, _model=None, _model_name=None))
        stack.enter_context(patch.object(app, "status", dict(running=False, message="", error=None)))
        self.cfg = dict(app.DEFAULT_CONFIG, setup_done=True)
        stack.enter_context(patch.object(app, "load_config", return_value=self.cfg))
        stack.enter_context(patch.object(app, "get_journals", return_value=[
            dict(id="S123", name="Journal", days=7, enabled=True)]))
        stack.enter_context(patch.object(app.journals, "fetch_journal", side_effect=OSError("offline")))
        self.arxiv = stack.enter_context(patch.object(fetch, "recent", side_effect=ConnectionError()))
        self.abstracts = stack.enter_context(patch.object(pipeline, "complete_abstracts", return_value=0))
        stack.enter_context(patch.object(sys, "argv", ["fetch_now.py"]))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("unexpected network")))
        self.hub = Mock()
        self.hub.snapshot_download.return_value = str(self.root)
        self.models = Mock()
        self.encoder = self.models.SentenceTransformer.return_value.encode
        self.encoder.side_effect = lambda texts, **kwargs: np.tile([[1., 0.]], (len(texts), 1))
        stack.enter_context(patch.dict(sys.modules, {"huggingface_hub": self.hub, "sentence_transformers": self.models}))
        db.init()

    def restore(self, count):
        with db.db() as c:
            c.executemany("INSERT INTO papers(id,title,abstract) VALUES(?,?,'Not in the backup')",
                          [(str(i), f"Paper {i}") for i in range(count)])
            c.executemany("INSERT INTO votes(paper_id,label) VALUES(?,?)",
                          [(str(i), 1 if i % 2 else -1) for i in range(count)])
        archive = local_backup.weekly()
        db.DB_PATH = self.root / "restored.db"
        db.init()
        self.assertEqual(local_backup.restore(archive.name)["missing"], count)
        return archive

    def missing(self):
        with db.db() as c:
            return c.execute("SELECT COUNT(*) FROM papers WHERE embedding IS NULL").fetchone()[0]

    def test_title_only_zip_restores_classifier_without_completing_a_scheduled_fetch(self):
        archive = self.restore(120)
        original = archive.read_bytes()
        scheduler.mark_run(date(2020, 1, 1))
        self.assertEqual(rank.score_all()[1], "empty")
        with patch.object(fetch_now.digest, "maybe_send") as send, patch("builtins.print"):
            self.assertEqual(fetch_now.main(), 1)
        send.assert_not_called()
        self.abstracts.assert_not_called()
        self.assertTrue(self.hub.snapshot_download.call_args.kwargs["local_files_only"])
        self.models.SentenceTransformer.assert_called_once_with(str(self.root), local_files_only=True)
        batches = [call.args[0] for call in self.encoder.call_args_list]
        self.assertEqual(list(map(len, batches)), [64, 56])
        self.assertEqual({text for batch in batches for text in batch}, {f"Paper {i}. " for i in range(120)})
        scores, mode = rank.score_all()
        self.assertEqual((len(scores), mode), (120, "classifier"))
        self.assertEqual(app.status["recovered_papers"], 120)
        self.assertEqual(scheduler.last_run(), "2020-01-01")
        self.assertEqual(app.load_download_state(), {})
        self.assertEqual(archive.read_bytes(), original)
        with self.assertRaises(app.NoSourcesAvailable):
            app.job_update()
        self.assertEqual(app.status["recovered_papers"], 0)
        self.assertEqual(self.encoder.call_count, 2)

    def test_missing_model_keeps_saved_vectors_and_allows_online_retry(self):
        self.restore(2)
        original = np.array([0., 1.], dtype=np.float32).tobytes()
        with db.db() as c:
            c.execute("UPDATE papers SET embedding=? WHERE id='0'", (original,))
        self.hub.snapshot_download.side_effect = FileNotFoundError("private path")
        with self.assertRaisesRegex(app.NoSourcesAvailable, "unavailable locally") as error:
            app.job_update()
        self.assertNotIn("private path", str(error.exception))
        self.models.SentenceTransformer.assert_not_called()
        self.assertEqual(self.missing(), 1)
        self.arxiv.side_effect = None
        self.arxiv.return_value = []
        app.job_update(automatic=True)
        self.models.SentenceTransformer.assert_called_once_with(self.cfg["model"])
        self.assertEqual(self.missing(), 0)
        with db.db() as c:
            self.assertEqual(c.execute("SELECT embedding FROM papers WHERE id='0'").fetchone()[0], original)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM votes").fetchone()[0], 2)

    def test_local_directory_and_interrupted_rebuild_resume_at_first_missing_paper(self):
        self.restore(65)
        self.cfg["model"] = str(self.root)
        self.encoder.side_effect = [np.ones((64, 2)), RuntimeError("interrupted"), np.ones((1, 2))]
        with self.assertRaisesRegex(app.NoSourcesAvailable, "interrupted"):
            app.job_update()
        self.assertEqual(self.missing(), 1)
        with self.assertRaisesRegex(app.NoSourcesAvailable, "1 saved paper"):
            app.job_update()
        self.assertEqual(self.missing(), 0)
        self.assertEqual([len(c.args[0]) for c in self.encoder.call_args_list], [64, 1, 1])
        self.models.SentenceTransformer.assert_called_once_with(str(self.root), local_files_only=True)
        self.hub.snapshot_download.assert_not_called()

    def test_real_abstract_replaces_the_title_only_vector_on_a_later_download(self):
        self.restore(1)
        with self.assertRaises(app.NoSourcesAvailable):
            app.job_update()
        self.assertEqual(self.missing(), 0)
        self.arxiv.side_effect = None
        self.arxiv.return_value = [dict(id="0", title="Full paper", abstract="Full abstract", authors="A.",
                                        published="2025-01-02", categories="math.AG", url="https://example.org/")]
        app.job_update(automatic=True)
        self.assertEqual(self.encoder.call_args.args[0], ["Full paper. Full abstract"])
        self.assertEqual(self.missing(), 0)

    def test_incompatible_model_does_not_mix_vector_sizes(self):
        self.restore(2)
        original = np.ones(3, dtype=np.float32).tobytes()
        with db.db() as c:
            c.execute("UPDATE papers SET embedding=? WHERE id='0'", (original,))
        with self.assertRaisesRegex(app.NoSourcesAvailable, "interrupted"):
            app.job_update()
        self.assertEqual(self.missing(), 1)
        with db.db() as c:
            self.assertEqual(c.execute("SELECT embedding FROM papers WHERE id='0'").fetchone()[0], original)

    def test_background_abstract_wins_over_stale_title_only_result(self):
        self.restore(1)

        def finish_search(texts, **kwargs):
            with db.db() as c:
                c.execute("UPDATE papers SET abstract='New text' WHERE id='0'")
            return np.ones((1, 2))

        self.encoder.side_effect = finish_search
        with self.assertRaises(app.NoSourcesAvailable):
            app.job_update()
        self.assertEqual(self.missing(), 1)
        self.assertEqual(app.status["recovered_papers"], 0)
        self.encoder.side_effect = None
        self.encoder.return_value = np.ones((1, 2))
        with self.assertRaisesRegex(app.NoSourcesAvailable, "1 saved paper"):
            app.job_update()
        self.assertEqual(self.encoder.call_args.args[0], ["Paper 0. New text"])
        self.assertEqual(self.missing(), 0)

    def test_empty_archive_does_not_open_a_model(self):
        with self.assertRaises(app.NoSourcesAvailable):
            app.job_update()
        self.hub.snapshot_download.assert_not_called()
        self.models.SentenceTransformer.assert_not_called()
