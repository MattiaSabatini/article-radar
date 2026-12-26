"""Verify the download entry points using a disposable profile and offline jobs."""
import sys
import tempfile
import threading
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import app
import db
import feedback
import fetch_now
import pipeline
import scheduler


class DownloadJobTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(db, "DB_PATH", root / "papers.db"))
        stack.enter_context(patch.object(app, "status", dict(running=False, message="", error=None)))
        stack.enter_context(patch.object(app, "load_config", return_value=dict(app.DEFAULT_CONFIG, setup_done=True)))
        stack.enter_context(patch.object(sys, "argv", ["fetch_now.py"]))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("unexpected network")))
        stack.enter_context(patch("builtins.print"))
        self.sync = stack.enter_context(patch.object(feedback, "sync_all", return_value={}))
        self.reset = stack.enter_context(patch.object(feedback, "reset"))
        self.update = stack.enter_context(patch.object(app, "_job_update"))
        self.backup = stack.enter_context(patch.object(app.local_backup, "weekly", return_value=None))
        self.send = stack.enter_context(patch.object(fetch_now.digest, "maybe_send", return_value=None))
        self.fill = stack.enter_context(patch.object(app.highlight, "fill", return_value=0))
        self.titles = stack.enter_context(patch.object(app, "start_title_search"))
        self.highlight = stack.enter_context(patch.object(app, "start_highlights"))
        self.restore = stack.enter_context(patch.object(app.local_backup, "restore", return_value={}))
        self.client = app.app.test_client()
        self.log = root / "auto_fetch.log"

    def wait_done(self):
        deadline = time.monotonic() + 5
        while app.status["running"] and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(app.status["running"])

    def test_running_manual_job_excludes_scheduled_job_and_records_no_success(self):
        entered, finish = threading.Event(), threading.Event()

        def working(automatic):
            entered.set()
            finish.wait(5)

        self.update.side_effect = working
        try:
            self.assertTrue(self.client.post("/api/update", json={}).get_json()["started"])
            self.assertTrue(entered.wait(5))
            self.assertEqual(fetch_now.main(), 0)
            self.assertIn("Skipped", self.log.read_text(encoding="utf-8"))
            self.assertIsNone(scheduler.last_run())
            self.backup.assert_not_called()
            self.send.assert_not_called()
            self.fill.assert_not_called()
            self.assertFalse(self.client.post("/api/update", json={}).get_json()["started"])
        finally:
            finish.set()
            self.wait_done()
        self.update.assert_called_once_with(False)
        self.titles.assert_called_once()
        self.assertIsNone(app.status["error"])
        with scheduler.download_lock() as acquired:
            self.assertTrue(acquired)

    def test_busy_slot_rejects_all_manual_download_paths_and_retries_import(self):
        with scheduler.download_lock() as acquired:
            self.assertTrue(acquired)
            self.assertFalse(app.job_update(automatic=True))
            self.assertFalse(app.start_up(app.load_config()))
            for url, data in [("update", {}), ("backfill", {"months": 1}), ("seed", {"text": "2601.01234"})]:
                result = self.client.post("/api/" + url, json=data).get_json()
                self.assertFalse(result["started"])
                if url == "seed":
                    self.assertIn("error", result)
            self.sync.return_value = {"seeds": {"2601.01234": 1}}
            with app.app.test_request_context("/api/papers"):
                app.sync_feedback_files()
            self.reset.assert_called_once()
        self.update.assert_not_called()
        self.assertFalse(app.status["running"])
        self.assertIn("Another download", app.status["message"])

    def test_scheduled_job_holds_lock_through_digest_then_releases_it(self):
        events = []

        def record(name):
            with scheduler.download_lock() as acquired:
                events.append((name, acquired))

        self.backup.side_effect = lambda: record("backup")
        self.update.side_effect = lambda automatic: record("automatic" if automatic else "manual")
        self.send.side_effect = lambda cfg: record("digest")
        self.fill.side_effect = lambda *a, **kw: record("highlight")
        result = dict(searched=0, found=0, stopped="")
        with patch.object(pipeline, "search_titles", return_value=result) as search:
            self.assertEqual(fetch_now.main(), 0)
            search.assert_called_once()
        self.assertEqual(events, [("backup", False), ("automatic", False), ("digest", False), ("highlight", True)])
        self.assertIsNotNone(scheduler.last_run())
        sys.argv.append("--if-missed")
        self.assertEqual(fetch_now.main(), 0)
        self.update.assert_called_once()
        self.send.assert_called_once()

    def test_restore_needs_both_slots_until_it_finishes(self):
        def restore():
            return self.client.post("/api/backups", json={"name": "sample.zip", "confirm": True})

        for lock in (scheduler.download_lock, scheduler.abstracts_lock):
            with lock() as acquired:
                self.assertTrue(acquired)
                self.assertEqual(restore().status_code, 409)
        self.restore.assert_not_called()
        with scheduler.abstracts_lock():
            self.assertEqual(pipeline.search_titles("unused")["stopped"], "another search is running")

        def inspect(name):
            with scheduler.download_lock() as download, scheduler.abstracts_lock() as abstracts:
                self.assertFalse(download)
                self.assertFalse(abstracts)
            return {}

        self.restore.side_effect = inspect
        self.assertEqual(restore().status_code, 200)
        self.restore.assert_called_once_with("sample.zip")

    def test_exception_and_worker_start_failure_release_the_lock(self):
        with patch.object(threading.Thread, "start", side_effect=RuntimeError("cannot start")):
            with self.assertRaises(RuntimeError):
                app.start_job(app.run_update_locked)
        self.assertFalse(app.status["running"])
        self.update.side_effect = RuntimeError("failed")
        self.assertTrue(app.start_job(app.run_update_locked))
        self.wait_done()
        self.assertIn("failed", app.status["error"])
        self.titles.assert_not_called()
        with scheduler.download_lock() as acquired:
            self.assertTrue(acquired)

    def test_unusable_lock_is_reported_as_error(self):
        (db.DB_PATH.parent / "download.lock").mkdir()
        self.assertFalse(app.start_job(app.run_update_locked))
        self.assertIn("Cannot lock", app.status["error"])
        self.assertEqual(fetch_now.main(), 1)
        self.assertIn("ERROR", self.log.read_text(encoding="utf-8"))
        self.assertIsNone(scheduler.last_run())
        self.update.assert_not_called()
        self.send.assert_not_called()
