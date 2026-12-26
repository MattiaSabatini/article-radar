"""Use disposable journal lists and simulated OpenAlex responses."""
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from threading import Event
from unittest.mock import patch

import app
import config_file
import db
import journallist
import scheduler


def journal(name, jid="", days=None, enabled=True):
    return dict(name=name, id=jid, days=days, enabled=enabled, mode="all")


class JournalDownloadTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.path = root / "data" / "journals.csv"
        stack.enter_context(patch.object(db, "DB_PATH", self.path.with_name("papers.db")))
        stack.enter_context(patch.object(journallist, "FILE", self.path))
        stack.enter_context(patch.multiple(app, CONFIG_PATH=root / "config.json", status={}))
        stack.enter_context(patch.object(app.journals, "configure"))
        stack.enter_context(patch("socket.socket.connect", side_effect=AssertionError("unexpected network")))
        self.resolve = stack.enter_context(patch.object(app.journals, "resolve",
                                                       return_value=dict(name="Resolved", id="S10")))
        self.measure = stack.enter_context(patch.object(app.journals, "measure_lookback", return_value={"days": 19}))
        self.fetch = stack.enter_context(patch.object(app.journals, "fetch_journal", return_value=[]))

    def test_settings_during_lookup_keep_edits_and_merge_only_unchanged_rows(self):
        before = [journal("A", "S1"), journal("Remove", "S2"), journal("Rename", "S3"),
                  journal("Set days", "S4"), journal("Disable", "S5"), journal("Unresolved")]
        journallist.write(before)
        saved = [journal("Added", "S6", 12), dict(before[4], enabled=False), before[5],
                 dict(before[3], days=72), before[0], dict(before[2], name="Custom", id="S7")]
        entered, resume = Event(), Event()

        def measuring(*args):
            entered.set()
            if not resume.wait(5):
                raise TimeoutError()
            return {"days": 19}

        self.measure.side_effect = measuring
        with scheduler.download_lock() as acquired, ThreadPoolExecutor(1) as pool:
            self.assertTrue(acquired)
            job = pool.submit(app.fetch_journal_papers, app.DEFAULT_CONFIG, 5)
            try:
                self.assertTrue(entered.wait(5))
                result = app.app.test_client().post("/api/config", json={"journals": saved})
                self.assertEqual(result.status_code, 200)
                self.assertEqual(journallist.read(), saved)
            finally:
                resume.set()
            self.assertEqual(job.result(timeout=5), (0, [], 6))
        saved[2] = journal("Resolved", "S10", 19)
        saved[4] = journal("A", "S1", 19)
        self.assertEqual(journallist.read(), saved)
        self.fetch.reset_mock()
        app.fetch_journal_papers(app.DEFAULT_CONFIG, 5)
        self.assertEqual([c.args[0]["id"] for c in self.fetch.call_args_list], ["S6", "S10", "S4", "S1", "S7"])
        self.resolve.assert_called_once()

    def test_removing_the_whole_list_during_resolution_keeps_it_empty(self):
        journallist.write([journal("By name")])

        def resolve(*args):
            journallist.write([])
            return {"id": "S1", "name": "Resolved"}

        self.resolve.side_effect = resolve
        self.assertEqual(app.fetch_journal_papers(app.DEFAULT_CONFIG, 5, mark_new=False), (0, [], 1))
        self.assertEqual(journallist.read(), [])

    def test_manual_changes_or_removal_during_download_survive(self):
        for content in (b"name;id;enabled;days\nNew;S2;1;10\nA;S1;1;\n", b"\xff", None):
            with self.subTest(content=content):
                journallist.write([journal("A", "S1")])

                def edit(*args):
                    if content is None:
                        self.path.unlink()
                    else:
                        self.path.write_bytes(content)
                    return {"days": 19}

                self.measure.side_effect = edit
                self.assertEqual(app.fetch_journal_papers(app.DEFAULT_CONFIG, 5), (0, [], 1))
                self.assertEqual(self.path.read_bytes() if self.path.exists() else None, content)

    def test_spreadsheet_save_during_staging_wins(self):
        journallist.write([journal("A", "S1")])
        latest = journallist.encode([journal("Manual", "S1", 42)])
        with patch.object(config_file.os, "fsync", side_effect=lambda fd: self.path.write_bytes(latest)):
            app.fetch_journal_papers(app.DEFAULT_CONFIG, 5)
        self.assertEqual(self.path.read_bytes(), latest)
        self.assertFalse(list(self.path.parent.glob("*.tmp")))

    def test_ambiguous_duplicates_wait_for_the_next_download(self):
        original = [journal("A", "S1"), journal("B", "S2")]
        journallist.write([original[0], original[0]])
        journallist.save_lookups(original, [dict(row, days=19) for row in original])
        self.assertEqual(journallist.read(), [original[0], original[0]])
        app.fetch_journal_papers(app.DEFAULT_CONFIG, 5)
        self.assertEqual(journallist.read(), [journal("A", "S1", 19)] * 2)
