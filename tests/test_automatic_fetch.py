"""Exercise the daily task and manual refresh against disposable, offline sources."""
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import app
import db
import fetch
import fetch_now
import journals
import scheduler


class DailyTimeTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.config = root / "config.json"
        self.config.write_text('{"auto_fetch_time":"13:00"}', encoding="utf-8")
        self.clock = datetime(2026, 12, 26, 12, 0)
        self.launcher = SimpleNamespace(executable="pythonw.exe", argv=["fetch_now.py"])
        stack.enter_context(patch.object(db, "DB_PATH", root / "papers.db"))
        stack.enter_context(patch.multiple(scheduler, HERE=root, WINDOWS=True, sys=self.launcher,
                                           datetime=SimpleNamespace(now=lambda: self.clock),
                                           time=SimpleNamespace(sleep=self.advance)))

    def advance(self, seconds):
        self.assertGreater(seconds, 0)
        self.assertLessEqual(seconds, 60)
        self.clock += timedelta(seconds=seconds)
        self.assertFalse((scheduler.HERE / "download.lock").exists())

    def test_noon_trigger_waits_for_one_without_reserving_the_download(self):
        scheduler.wait_for_daily_time()
        self.assertEqual(self.clock, datetime(2026, 12, 26, 13))
        scheduler.wait_for_daily_time()
        self.assertEqual(self.clock, datetime(2026, 12, 26, 13))
        self.clock += timedelta(hours=2)
        scheduler.wait_for_daily_time()
        self.assertEqual(self.clock, datetime(2026, 12, 26, 15))

    def test_manual_runs_and_cron_do_not_wait(self):
        self.launcher.executable = "python.exe"
        scheduler.wait_for_daily_time()
        self.launcher.executable = "pythonw.exe"
        self.launcher.argv.append("--if-missed")
        scheduler.wait_for_daily_time()
        self.launcher.argv.pop()
        with patch.object(scheduler, "WINDOWS", False):
            scheduler.wait_for_daily_time()
        self.assertEqual(self.clock.hour, 12)

    def test_legacy_task_is_still_recognized(self):
        def query(args):
            return SimpleNamespace(returncode=0 if args[-1] == scheduler.OLD_TASK_NAME else 1)

        with patch.object(scheduler, "_run", side_effect=query):
            self.assertTrue(scheduler.task_installed())


class AutomaticFetchTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.log = root / "auto_fetch.log"
        stack.enter_context(patch.object(db, "DB_PATH", root / "papers.db"))
        stack.enter_context(patch.object(sys, "argv", ["fetch_now.py"]))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("unexpected network")))
        stack.enter_context(patch("builtins.print"))
        stack.enter_context(patch.object(app, "status", dict(running=False, message="", error=None)))
        stack.enter_context(patch.object(app, "load_config", return_value=dict(app.DEFAULT_CONFIG)))
        self.sources = [{"name": "Example", "id": "S123", "enabled": True, "days": 7}]
        stack.enter_context(patch.object(app, "get_journals", return_value=self.sources))
        self.journal = stack.enter_context(patch.object(journals, "fetch_journal", return_value=[]))
        self.arxiv = stack.enter_context(patch.object(fetch, "recent", return_value=[]))
        self.finish = stack.enter_context(patch.object(app, "finish_papers", return_value=0))
        self.backup = stack.enter_context(patch.object(app.local_backup, "weekly", return_value=None))
        self.digest = stack.enter_context(patch.object(fetch_now.digest, "maybe_send", return_value=None))
        self.highlight = stack.enter_context(patch.object(app.highlight, "fill", return_value=0))
        self.search = stack.enter_context(patch.object(app.pipeline, "search_titles",
                                          return_value={"found": 0, "searched": 0, "stopped": ""}))
        db.init()
        self.today = date.today().isoformat()
        previous = date.today() - timedelta(days=9)
        self.old = previous.isoformat()
        self.before = dict(arxiv_ok=self.old, journals_ok=self.old, deep=self.old)
        app.save_download_state(self.before)
        scheduler.mark_run(previous)

    def test_outage_preserves_dates_and_retry_processes_empty_results(self):
        self.journal.side_effect = OSError("offline")
        self.arxiv.side_effect = fetch.ArxivIncomplete([], OSError("offline"))
        self.assertEqual(fetch_now.main(), 1)
        self.assertIn("ERROR No source", self.log.read_text(encoding="utf-8"))
        self.assertIn("had an error", app.tray_problem())
        self.assertEqual(scheduler.last_run(), self.old)
        self.assertEqual(app.load_download_state(), self.before)
        self.assertNotIn("fetched_ok_at", app.status)
        self.assertTrue(fetch_now.missed_today(datetime.now().replace(hour=23, minute=59)))
        self.backup.assert_called_once()
        for action in (self.finish, self.digest, self.highlight, self.search):
            action.assert_not_called()
        self.journal.side_effect = self.arxiv.side_effect = None
        self.assertEqual(fetch_now.main(), 0)
        self.assertEqual(scheduler.last_run(), self.today)
        self.assertEqual(app.load_download_state(), dict.fromkeys(self.before, self.today))
        self.assertEqual(self.digest.call_count, 1)
        self.assertIsNone(app.tray_problem())

    def test_empty_journal_result_counts_even_when_arxiv_fails(self):
        self.arxiv.side_effect = TimeoutError()
        self.assertEqual(fetch_now.main(), 0)
        self.assertEqual(scheduler.last_run(), self.today)
        self.assertEqual(app.load_download_state(), dict(self.before, journals_ok=self.today))
        self.assertIn("arXiv unavailable", self.log.read_text(encoding="utf-8"))

    def test_empty_arxiv_result_counts_even_when_journals_fail(self):
        self.journal.side_effect = OSError()
        self.assertEqual(fetch_now.main(), 0)
        self.assertEqual(app.load_download_state(), dict(self.before, arxiv_ok=self.today))
        self.assertEqual(scheduler.last_run(), self.today)

    def test_rate_limit_does_not_count_unchecked_journals(self):
        self.sources.append(dict(self.sources[0], id="S456"))
        self.journal.side_effect = journals.RateLimited("limit reached")
        self.arxiv.side_effect = fetch.ArxivIncomplete([], OSError())
        self.assertEqual(fetch_now.main(), 1)
        self.journal.assert_called_once()
        self.assertEqual(scheduler.last_run(), self.old)
        self.assertEqual(app.load_download_state(), self.before)

    def test_disabled_or_unresolved_journals_do_not_count(self):
        self.sources[0]["enabled"] = False
        self.sources.append(dict(name="Unknown", enabled=True, id=""))
        self.arxiv.side_effect = TimeoutError()
        with patch.object(journals, "resolve", return_value=None):
            self.assertEqual(fetch_now.main(), 1)
        self.journal.assert_not_called()
        self.assertEqual(scheduler.last_run(), self.old)
        self.assertEqual(app.load_download_state(), self.before)

    def test_one_journal_succeeds_while_other_sources_fail(self):
        self.sources.append(dict(self.sources[0], id="S456", name="Other"))
        paper = dict(id="oa:W123", title="Journal article", source="journal", authors="", abstract="",
                     url="https://example.org/a", published=self.today, categories="")
        self.journal.side_effect = [[paper], OSError()]
        self.arxiv.side_effect = fetch.ArxivIncomplete([], OSError())
        self.assertEqual(fetch_now.main(), 0)
        self.assertEqual(scheduler.last_run(), self.today)
        self.assertEqual(app.load_download_state(), self.before)  # Both groups still need catch-up.
        self.finish.assert_called_once()
        with db.db() as c:
            self.assertEqual(c.execute("SELECT id FROM papers").fetchone()[0], "oa:W123")

    def test_interrupted_arxiv_page_is_kept_without_marking_run_complete(self):
        self.sources.clear()

        def partial():
            yield SimpleNamespace(entry_id="https://arxiv.org/abs/2601.01234v1", title="Early page",
                                  authors=[], summary="Text", published=datetime.now(timezone.utc), categories=[])
            raise ConnectionError("disconnected")

        with patch.object(fetch, "_client") as client:
            client.return_value.results.return_value = partial()
            with self.assertRaises(fetch.ArxivIncomplete) as interrupted:
                fetch._gather(None)
        self.arxiv.side_effect = interrupted.exception
        with patch.object(app.pipeline, "embed_missing", return_value=1) as recover:
            self.assertEqual(fetch_now.main(), 1)
        self.assertTrue(recover.call_args.kwargs["local_only"])
        self.assertEqual(scheduler.last_run(), self.old)
        self.assertEqual(app.load_download_state(), self.before)
        self.finish.assert_not_called()  # do not request additional abstracts after the outage
        self.digest.assert_not_called()
        self.assertIn("offline ranking for 1 saved paper", self.log.read_text(encoding="utf-8"))
        with db.db() as c:
            self.assertEqual(c.execute("SELECT id FROM papers").fetchone()[0], "2601.01234")

    def test_manual_refresh_reports_total_failure_without_clearing_last_success(self):
        self.sources.clear()
        self.arxiv.side_effect = fetch.ArxivIncomplete([], OSError())
        previous = datetime.now() - timedelta(days=1)
        app.status["fetched_ok_at"] = previous
        client = app.app.test_client()
        self.assertTrue(client.post("/api/update", json={}).get_json()["started"])
        deadline = time.monotonic() + 5
        while app.status["running"] and time.monotonic() < deadline:
            time.sleep(0.01)
        result = client.get("/api/status").get_json()
        self.assertFalse(result["running"])
        self.assertIn("No source", result["error"])
        self.assertEqual(app.status["fetched_ok_at"], previous)
        self.assertEqual(app.load_download_state(), self.before)
