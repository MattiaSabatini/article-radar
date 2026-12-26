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
import fetch_now
import journallist
import pipeline
import scheduler


class DownloadJobTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        stack.enter_context(patch.object(db, "DB_PATH", root / "papers.db"))
        self.config = root / "config.json"
        stack.enter_context(patch.object(app, "CONFIG_PATH", self.config))
        stack.enter_context(patch.object(journallist, "FILE", root / "journals.csv"))
        stack.enter_context(patch.object(app, "status", dict(running=False, message="", error=None)))
        stack.enter_context(patch.object(app, "load_config", return_value=dict(app.DEFAULT_CONFIG, setup_done=True)))
        stack.enter_context(patch.object(sys, "argv", ["fetch_now.py"]))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("unexpected network")))
        stack.enter_context(patch("builtins.print"))
        self.update = stack.enter_context(patch.object(app, "_job_update"))
        self.backup = stack.enter_context(patch.object(app.local_backup, "weekly", return_value=None))
        self.send = stack.enter_context(patch.object(fetch_now.digest, "maybe_send", return_value=None))
        self.fill = stack.enter_context(patch.object(app.highlight, "fill", return_value=0))
        self.titles = stack.enter_context(patch.object(app, "start_title_search"))
        self.highlight = stack.enter_context(patch.object(app, "start_highlights"))
        self.restore = stack.enter_context(patch.object(app.local_backup, "restore", return_value={}))
        self.client = app.app.test_client()
        self.log = root / "auto_fetch.log"

    def test_open_uses_the_same_download_lock_as_manual_and_scheduled_fetches(self):
        entered, finish = threading.Event(), threading.Event()

        def working(*args):
            entered.set()
            finish.wait(5)
            return []

        self.update.side_effect = working
        with patch.object(app, "load_config", return_value=dict(app.DEFAULT_CONFIG, setup_done=True)):
            with scheduler.download_lock() as acquired:
                self.assertTrue(acquired)
                self.assertFalse(app.fetch_on_open())
                self.update.assert_not_called()
            try:
                self.assertTrue(app.fetch_on_open())
                self.assertTrue(entered.wait(3))
                self.assertTrue(self.client.get("/api/status").get_json()["running"])
                self.assertFalse(app.fetch_on_open())
                self.assertFalse(self.client.post("/api/update", json={}).get_json()["started"])
            finally:
                finish.set()
                self.wait_done()
        self.update.assert_called_once()
        self.assertIsNone(app.status["error"])
        self.assertIsNone(scheduler.last_run())

    def wait_done(self):
        deadline = time.monotonic() + 5
        while app.status["running"] and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertFalse(app.status["running"])

    def test_progress_clears_after_failure_and_success(self):
        samples = []

        def working(automatic):
            samples.append(app.status["progress"])
            app.status.update(progress=0.0)
            app.step("Embeddings", 999, 1000)
            if self.update.call_count == 1:
                raise RuntimeError("interrupted")
            samples.append(app.status["progress"])
            app.step("Embeddings", 1, 1)

        self.update.side_effect = working
        for failed in (True, False):
            self.assertTrue(self.client.post("/api/update", json={}).get_json()["started"])
            self.wait_done()
            status = self.client.get("/api/status").get_json()
            self.assertEqual(bool(status["error"]), failed)
            self.assertFalse(status["running"])
            self.assertIsNone(status["progress"])
            self.assertEqual(status["step"], "")
        self.assertEqual(samples[:2], [None, None])
        self.assertGreater(samples[2], 0.99)
        self.assertLess(samples[2], 1)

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
            response = self.client.post("/api/update", json={})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.get_json(), {"started": False, "error": app.DOWNLOAD_BUSY})
            self.assertTrue(app.status["running"])
        finally:
            finish.set()
            self.wait_done()
        self.update.assert_called_once_with(False)
        self.titles.assert_called_once()
        self.assertIsNone(app.status["error"])
        with scheduler.download_lock() as acquired:
            self.assertTrue(acquired)

    def test_busy_slot_rejects_all_manual_download_paths(self):
        with scheduler.download_lock() as acquired:
            self.assertTrue(acquired)
            self.assertFalse(app.job_update(automatic=True))
            self.assertFalse(app.start_up(app.load_config()))
            for url, data in [("update", {}), ("backfill", {"months": 1}), ("seed", {"text": "2601.01234"})]:
                response = self.client.post("/api/" + url, json=data)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.get_json(), {"started": False, "error": app.DOWNLOAD_BUSY})
        self.update.assert_not_called()
        self.assertFalse(app.status["running"])
        self.assertIn("Another download", app.status["message"])

    def test_setup_retry_keeps_one_reservation_from_save_through_seeds_and_fetch(self):
        body = {"categories": "quant-ph", "seeds": "2601.01234", "daily": True, "desktop": True}
        events = []

        def check_lock(stage):
            with scheduler.download_lock() as acquired:
                events.append((stage, acquired))

        save = app.save_config

        def save_settings(cfg):
            check_lock("save")
            save(cfg)

        with ExitStack() as stack:
            stack.enter_context(patch.object(app, "save_config", side_effect=save_settings))
            stack.enter_context(patch.object(scheduler, "task_installed", return_value=False))
            task = stack.enter_context(patch.object(scheduler, "install_task", side_effect=lambda t: check_lock("task")))
            icon = stack.enter_context(patch.object(app.shortcut, "create", side_effect=lambda: check_lock("icon")))
            seeds = stack.enter_context(patch.object(app, "job_seed", side_effect=lambda ids: check_lock("seeds")))
            self.update.side_effect = lambda automatic: check_lock("fetch")
            with scheduler.download_lock() as acquired:
                self.assertTrue(acquired)
                response = self.client.post("/api/setup", json=body)
                self.assertEqual(response.status_code, 409)
                self.assertEqual(response.get_json(), {"started": False, "error": app.DOWNLOAD_BUSY})
                self.assertFalse(self.config.exists())
                self.assertEqual(events, [])
                self.assertFalse(app.status["running"])
            self.assertEqual(events, [])  # No automatic retry.
            response = self.client.post("/api/setup", json=body)
            self.assertTrue(response.get_json()["started"])
            self.assertEqual(response.get_json()["seeds"], 1)
            self.wait_done()
            task.assert_called_once()
            icon.assert_called_once()
            seeds.assert_called_once_with(["2601.01234"])
            self.update.assert_called_once_with(False)
            self.assertEqual(events, [(s, False) for s in ("save", "task", "icon", "seeds", "fetch")])
            self.assertTrue(app.config_file.read(self.config)["setup_done"])
        with scheduler.download_lock() as acquired:
            self.assertTrue(acquired)

    def test_busy_backfill_leaves_settings_untouched_until_retry(self):
        settings = {"categories": ["math.AG"], "journals": [{"name": "Example", "id": "S123"}]}
        body = {"months": 6, "settings": settings}
        with patch.object(app, "job_backfill") as backfill:
            with scheduler.download_lock():
                response = self.client.post("/api/backfill", json=body)
                self.assertEqual(response.status_code, 409)
                self.assertFalse(self.config.exists())
                self.assertFalse(journallist.FILE.exists())
                backfill.assert_not_called()
            with patch.object(app, "save_config", side_effect=PermissionError()):
                self.assertEqual(self.client.post("/api/backfill", json=body).status_code, 500)
            backfill.assert_not_called()
            response = self.client.post("/api/backfill", json=body).get_json()
            self.assertTrue(response["started"])
            self.wait_done()
            backfill.assert_called_once_with(6)
            self.assertEqual(response["settings"]["categories"], ["math.AG"])
            self.assertEqual(journallist.read()[0]["id"], "S123")
            # A browser with the previous page open still posts only the month count.
            self.assertTrue(self.client.post("/api/backfill", json={"months": 3}).get_json()["started"])
            self.wait_done()
            backfill.assert_called_with(3)

    def test_busy_downloader_does_not_block_reading_or_feedback(self):
        db.init()
        with db.db() as c:
            c.execute("INSERT INTO papers(id,title) VALUES('a','Sample')")
        with scheduler.download_lock(), patch.object(app.rank, "score_all", return_value=({}, "no seeds")):
            response = self.client.get("/api/papers?view=archive&q=Sample").get_json()
            self.assertEqual([paper["id"] for paper in response["papers"]], ["a"])
            self.assertTrue(self.client.post("/api/vote", json={"id": "a", "label": 1}).get_json()["ok"])
            self.assertTrue(self.client.post("/api/bookmark", json={"id": "a", "saved": True}).get_json()["saved"])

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
        result = self.client.post("/api/setup", json={"seeds": "2601.01234"})
        self.assertEqual(result.status_code, 500)
        self.assertIn("Cannot lock", result.get_json()["error"])
        self.assertFalse(self.config.exists())
        self.assertEqual(fetch_now.main(), 1)
        self.assertIn("ERROR", self.log.read_text(encoding="utf-8"))
        self.assertIsNone(scheduler.last_run())
        self.update.assert_not_called()
        self.send.assert_not_called()
