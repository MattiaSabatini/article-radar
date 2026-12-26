"""Local-only backup, retention, recovery and CSV regression tests."""
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

import app
import db
import feedback
import local_backup as backup
import pipeline


class LocalBackupTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.replace(db, "DB_PATH", self.root / "papers.db")
        self.replace(feedback, "SEEDS", feedback.Store("seeds.csv", "seeds"))
        self.replace(feedback, "FEEDBACK", feedback.Store("feedback.csv", "feedback"))
        self.replace(feedback, "STORES", (feedback.SEEDS, feedback.FEEDBACK))
        offline = patch("socket.socket.connect", side_effect=AssertionError("network access"))
        offline.start()
        self.addCleanup(offline.stop)
        db.init()
        self.start = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.journals = self.root / "journals.csv"
        self.journals.write_text("enabled,name,id,days\n1,Test,S100,7\n", encoding="utf-8")
        (self.root / "digest_state.json").write_text('{"last_sent":"2025-12-30"}', encoding="utf-8")
        with db.db() as c:
            c.execute("INSERT INTO papers(id,title,abstract,doi,arxiv_id,source,embedding) "
                      "VALUES('doi:10.1/test','Article title','PRIVATE ABSTRACT','10.1/test','2510.11111','journal',X'12')")
            c.execute("INSERT INTO papers(id,title,later) VALUES('2510.11112','Postponed','2025-12-31')")
            c.execute("INSERT INTO seeds(paper_id,ts) VALUES('2510.11113','2025-12-01')")
            c.execute("INSERT INTO votes(paper_id,label,ts) VALUES('doi:10.1/test',1,'2025-12-29 10:00:00')")
            c.execute("INSERT INTO digest_sent(paper_id,sent_on) VALUES('doi:10.1/test','2025-12-30')")

    def replace(self, module, key, value):
        ctx = patch.object(module, key, value)
        ctx.start()
        self.addCleanup(ctx.stop)

    def profile(self):
        with db.db() as c:
            return backup._snapshot(c)

    def test_hourly_checks_without_downloads_keep_three_weekly_backups(self):
        now = self.start
        weekly = backup.weekly
        created = []

        def check_now():
            path = weekly(now)
            if path:
                created.append(backup.timestamp(path))
            return path

        def sleep(seconds):
            nonlocal now
            self.assertEqual(seconds, 3600)
            if now == self.start + timedelta(days=21):
                raise StopIteration
            now += timedelta(seconds=seconds)

        self.replace(app, "status", {})
        with patch.object(app, "time") as clock, patch.object(backup, "weekly", side_effect=check_now) as check, \
                patch.object(app, "start_highlights"), patch.object(app, "start_job") as download:
            clock.sleep.side_effect = sleep
            self.assertFalse(app.start_up({"fetch_on_start": False}))
            self.assertEqual(created, [self.start])
            with self.assertRaises(StopIteration):
                app.backup_watcher()
            download.assert_not_called()
            self.assertEqual(check.call_count, 1 + 21 * 24)
        self.assertEqual(created, [self.start + timedelta(days=d) for d in (0, 7, 14, 21)])
        self.assertEqual([backup.timestamp(p) for p in backup.available()], list(reversed(created[-3:])))

    def test_hourly_check_recovers_from_a_temporary_failure(self):
        self.replace(app, "status", {})
        warnings = []

        def sleep(seconds):
            warnings.append(app.status.get("backup_error"))
            if len(warnings) == 3:
                raise StopIteration

        results = [OSError("private path"), None]
        with patch.object(app, "time") as clock, patch.object(backup, "weekly", side_effect=results) as check:
            clock.sleep.side_effect = sleep
            with self.assertRaises(StopIteration):
                app.backup_watcher()
            self.assertEqual(check.call_count, 2)
        self.assertIsNone(warnings[0])
        self.assertIn("OSError", warnings[1])
        self.assertNotIn("private path", warnings[1])
        self.assertIsNone(warnings[2])

    def test_recent_backup_skips_database(self):
        backup.weekly(self.start)
        with patch.object(db, "db", side_effect=AssertionError("unexpected database access")):
            self.assertIsNone(backup.weekly(self.start + timedelta(days=6, hours=23)))

    def test_scheduled_backup_completed_while_waiting_prevents_duplicate(self):
        first = backup.weekly(self.start)
        with patch.object(backup, "available", side_effect=[[], [first]]):
            self.assertIsNone(backup.weekly(self.start + timedelta(minutes=1)))
        self.assertEqual(backup.available(), [first])

    def test_weekly_rotation_after_verification_only(self):
        first = backup.weekly(self.start)
        self.assertIsNone(backup.weekly(self.start + timedelta(days=6, hours=23)))
        other = first.parent / "other.zip"
        other.write_bytes(b"untouched")
        with zipfile.ZipFile(first) as z:
            self.assertEqual(z.namelist(), ["profile.json"])
            data = z.read("profile.json")
            self.assertNotIn(b"PRIVATE ABSTRACT", data)
            self.assertNotIn(b"embedding", data)
            self.assertEqual(json.loads(data), self.profile())
        second = backup.weekly(self.start + timedelta(days=7))
        third = backup.weekly(self.start + timedelta(days=14))
        with patch.object(backup, "_read", side_effect=ValueError("incomplete ZIP")):
            with self.assertRaises(ValueError):
                backup.weekly(self.start + timedelta(days=21))
        self.assertEqual(backup.available(), [third, second, first])
        fourth = backup.weekly(self.start + timedelta(days=21))
        self.assertEqual(backup.available(), [fourth, third, second])
        self.assertEqual(other.read_bytes(), b"untouched")
        self.assertFalse(list(first.parent.glob("*.tmp")))

    def test_empty_database_round_trip_and_later_backfill(self):
        original = self.profile()
        path = backup.weekly(self.start)
        db.DB_PATH = self.root / "empty.db"
        db.init()
        self.assertIsNone(backup.weekly(self.start + timedelta(days=14)))
        self.journals.unlink()
        (self.root / "digest_state.json").unlink()
        result = backup.restore(path.name)
        self.assertEqual(result["missing"], 2)
        self.assertEqual(self.profile(), original)
        self.assertEqual(feedback.FEEDBACK._read(), {"doi:10.1/test": 1})
        self.assertFalse(feedback.sync_all())
        paper = dict(id="2510.11111", title="Updated title", abstract="Full abstract", authors="A.",
                     published="2025-10-10", url="https://arxiv.org/abs/2510.11111", categories="test")
        self.assertEqual(pipeline.save_papers([paper], mark_new=False), 0)
        with db.db() as c:
            row = c.execute("SELECT id,abstract,label FROM papers JOIN votes ON votes.paper_id=id").fetchone()
            self.assertEqual(tuple(row), ("doi:10.1/test", "Full abstract", 1))

    def test_restore_over_existing_keeps_cached_papers_and_recovery_point(self):
        original = self.profile()
        path = backup.weekly(self.start)
        with db.db() as c:
            c.execute("UPDATE votes SET label=-1")
        modified = self.profile()
        backup.restore(path.name)
        self.assertEqual(self.profile(), original)
        self.assertEqual(backup._read(backup.available()[0]), modified)
        with db.db() as c:
            self.assertEqual(c.execute("SELECT abstract FROM papers WHERE doi IS NOT NULL").fetchone()[0],
                             "PRIVATE ABSTRACT")

    def test_invalid_or_unconfirmed_restore_leaves_profile_unchanged(self):
        client = app.app.test_client()
        path = backup.weekly(self.start)
        original = self.profile()
        self.assertEqual(client.get("/api/backups").get_json()["files"][0]["name"], path.name)
        self.assertEqual(client.get("/api/backups", base_url="https://example.org").status_code, 403)
        for request in ({"name": path.name}, {"name": "../" + path.name, "confirm": True}):
            self.assertEqual(client.post("/api/backups", json=request).status_code, 400)
        path.write_bytes(b"incomplete")
        self.assertEqual(client.post("/api/backups", json={"name": path.name, "confirm": True}).status_code, 400)
        self.assertEqual(self.profile(), original)

    def test_failed_restore_keeps_all_three_backups_and_live_profile(self):
        first = backup.weekly(self.start)
        backup.weekly(self.start + timedelta(days=7))
        backup.weekly(self.start + timedelta(days=14))
        files = backup.available()
        self.journals.write_text("enabled,name,id,days\n1,Other,S200,5\n", encoding="utf-8")
        with db.db() as c:
            c.execute("UPDATE votes SET label=-1")
        current = self.profile()
        with patch.object(backup, "_replace", side_effect=PermissionError("locked")):
            with self.assertRaises(PermissionError):
                backup.restore(first.name)
        self.assertEqual(self.profile(), current)
        self.assertEqual(backup.available(), files)
        self.assertFalse(any(store.pending_file.exists() for store in feedback.STORES))

    def test_bookmarks_alone_restore_titles_order_and_recovery_copy(self):
        db.DB_PATH = self.root / "only-bookmarks.db"
        db.init()
        with db.db() as c:
            c.execute("INSERT INTO papers(id,title) VALUES('b','Second'),('a','First')")
            c.execute("INSERT INTO bookmarks VALUES('b'),('a')")
        path = backup.weekly(self.start)
        db.DB_PATH = self.root / "new.db"
        db.init()
        with db.db() as c:
            c.execute("INSERT INTO papers(id,title) VALUES('other','Other')")
            c.execute("INSERT INTO bookmarks VALUES('other')")
        self.assertEqual(backup.restore(path.name)["missing"], 2)
        self.assertEqual(self.profile()["bookmarks"], [["b"], ["a"]])
        self.assertEqual(backup._read(backup.available()[0])["bookmarks"], [["other"]])
        with db.db() as c:
            self.assertEqual(c.execute("SELECT title FROM papers WHERE id='b'").fetchone()[0], "Second")

    def test_old_backup_preserves_current_bookmarks_and_invalid_new_backup_is_rejected(self):
        old = self.profile()
        old["version"] = 1
        del old["bookmarks"]
        path = backup._write(old, self.start)
        with db.db() as c:
            c.execute("INSERT INTO bookmarks VALUES('2510.11112')")
        backup.restore(path.name)
        current = self.profile()
        self.assertEqual(current["bookmarks"], [["2510.11112"]])
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("profile.json", json.dumps(dict(current, bookmarks=[["missing"]])))
        with self.assertRaises(ValueError):
            backup.restore(path.name)
        self.assertEqual(self.profile(), current)

    def test_old_csv_restore_retains_unknown_journals(self):
        db.DB_PATH = self.root / "empty.db"
        db.init()
        store = feedback.FEEDBACK
        store.file.write_text("label,id,title\n1,doi:10.1/test,A\n-1,oa:W100,B\n1,2510.11111,C\n")
        self.assertEqual(store.sync(), {"2510.11111": 1})
        store.apply_ids({"2510.11111": 1})
        store.export()
        self.assertEqual(store._read(), {"2510.11111": 1, "doi:10.1/test": 1, "oa:W100": -1})

    def test_locked_csv_does_not_replace_database_votes(self):
        store = feedback.FEEDBACK
        store.export()
        store.apply_ids({"doi:10.1/test": -1})
        store.pending_file.touch()
        with patch("pathlib.Path.replace", side_effect=PermissionError("locked")):
            store.flush()
        self.assertTrue(store.pending_file.exists())
        self.assertEqual(store._read()["doi:10.1/test"], 1)
        feedback.Store("feedback.csv", "feedback").sync()
        self.assertFalse(store.pending_file.exists())
        self.assertEqual(store._read()["doi:10.1/test"], -1)
