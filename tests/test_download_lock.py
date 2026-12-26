"""Use real OS locks and independent Python processes, with no network or installed app."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import db
import scheduler


class DownloadLockTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = patch.object(db, "DB_PATH", Path(tmp.name) / "data" / "papers.db")
        path.start()
        self.addCleanup(path.stop)
        self.folder = db.DB_PATH.parent

    def probe(self, name="download_lock"):
        # Exit with the handle still open. No Python cleanup gets a chance to release it.
        code = """
import os, sys
from pathlib import Path
import db, scheduler
db.DB_PATH = Path(sys.argv[1])
with getattr(scheduler, sys.argv[2])() as acquired:
    os._exit(0 if acquired else 2)
"""
        child = subprocess.run([sys.executable, "-B", "-c", code, str(db.DB_PATH), name],
                               cwd=scheduler.HERE, capture_output=True, timeout=15)
        self.assertIn(child.returncode, (0, 2), child.stderr)
        return child.returncode == 0

    def test_age_does_not_allow_a_second_process_to_start(self):
        with scheduler.download_lock() as acquired:
            self.assertTrue(acquired)
            os.utime(self.folder / "download.lock", (1000000000, 1000000000))
            self.assertFalse(self.probe())
            with scheduler.download_lock() as again:
                self.assertFalse(again)
        self.assertTrue(self.probe())

    def test_crash_releases_lock_immediately_even_with_legacy_pid_file(self):
        self.folder.mkdir()
        path = self.folder / "download.lock"
        path.write_text("123456", encoding="utf-8")
        self.assertTrue(self.probe())
        self.assertTrue(path.exists())
        self.assertTrue(self.probe())
        with scheduler.download_lock() as acquired:
            self.assertTrue(acquired)

    def test_background_slot_is_independent_and_released_after_exception(self):
        with self.assertRaisesRegex(RuntimeError, "interrupted"):
            with scheduler.abstracts_lock() as acquired:
                self.assertTrue(acquired)
                self.assertFalse(self.probe("abstracts_lock"))
                self.assertTrue(self.probe())
                raise RuntimeError("interrupted")
        self.assertTrue(self.probe("abstracts_lock"))
        self.assertTrue(self.probe("abstracts_lock"))

    def test_unusable_path_is_an_error_not_another_download(self):
        (self.folder / "download.lock").mkdir(parents=True)
        with self.assertRaises(OSError):
            with scheduler.download_lock():
                self.fail("An unusable lock must prevent a download")
