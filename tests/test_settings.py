"""Settings and setup use a disposable profile. No actual tasks, mail or downloads."""
import os
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import app
import config_file
import db
import journallist


class SettingsTests(unittest.TestCase):
    def test_conflicting_setting_does_not_save_other_fields(self):
        app.save_config({**app.DEFAULT_CONFIG, "new_days": 7, "hide_below_score": 8})
        draft = {"new_days": "10", "hide_below_score": "12",
                 "settings_base": {"new_days": 5, "hide_below_score": 8}}
        response = self.client.post("/api/config", json=draft)
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["settings_conflicts"], ["new_days"])
        self.assertEqual(app.load_config()["hide_below_score"], 8)
        draft["settings_base"]["new_days"] = 7
        self.assertEqual(self.client.post("/api/config", json=draft).status_code, 200)
        self.assertEqual(app.load_config()["new_days"], 10)
        # Two browsers choosing the same value do not conflict.
        self.assertEqual(self.client.post("/api/config", json=draft).status_code, 200)
        other = {"fetch_on_start": False, "settings_base": {"fetch_on_start": True}}
        self.assertEqual(self.client.post("/api/config", json=other).status_code, 200)
        self.assertEqual(app.load_config()["new_days"], 10)

    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory())).resolve()
        self.path = self.root / "config.json"
        self.csv = self.root / "data" / "journals.csv"
        stack.enter_context(patch.object(app, "CONFIG_PATH", self.path))
        stack.enter_context(patch.object(db, "DB_PATH", self.csv.with_name("papers.db")))
        stack.enter_context(patch.object(journallist, "FILE", self.csv))
        stack.enter_context(patch.object(app.journals, "configure"))
        self.task = stack.enter_context(patch.object(app.scheduler, "install_task"))
        self.shortcut = stack.enter_context(patch.object(app.shortcut, "create"))
        self.job = stack.enter_context(patch.object(app, "start_job"))
        self.client = app.app.test_client()
        self.journal = {"name": "Física, A", "id": "S123", "days": 12, "enabled": False}
        self.changes = {"categories": ["math.AG"], "auto_fetch_time": "09:30",
                        "digest_top_n": 8, "journals": [self.journal]}

    def test_backfill_rechecks_settings_and_does_not_expose_secrets(self):
        app.save_config({**app.DEFAULT_CONFIG, "smtp_password": "current-secret"})
        settings = {"smtp_password": "draft-secret", "settings_base": {"smtp_password": "previous-secret"}}
        response = self.client.post("/api/backfill", json={"settings": settings})
        self.assertEqual(response.status_code, 409)
        self.assertEqual(response.json["settings_conflicts"], ["smtp_password"])
        self.assertNotIn(b"secret", response.data)
        self.job.assert_not_called()
        self.assertEqual(app.load_config()["smtp_password"], "current-secret")

    def test_settings_round_trip_and_standalone_csv_write(self):
        self.assertEqual(app.load_config(), app.DEFAULT_CONFIG)
        result = self.client.post("/api/config", json=self.changes)
        self.assertEqual(result.status_code, 200)
        cfg = app.load_config()
        self.assertNotIn("journals", cfg)
        for key in ("categories", "auto_fetch_time", "digest_top_n"):
            self.assertEqual(cfg[key], self.changes[key])
        self.assertEqual(journallist.read(), [dict(self.journal, mode="all")])
        self.assertEqual(result.get_json()["journals"], journallist.read())
        original = self.csv.read_bytes()
        self.assertTrue(original.startswith(b"\xef\xbb\xbf"))
        with patch.object(os, "fsync", side_effect=OSError):
            with self.assertRaises(OSError):
                journallist.write([])
        self.assertEqual(self.csv.read_bytes(), original)
        self.assertEqual(self.client.post("/api/config", json={"journals": []}).status_code, 200)
        self.assertEqual(journallist.read(), [])

    def test_other_settings_and_backfill_keep_the_latest_journals(self):
        phone = app.app.test_client()
        journallist.write([self.journal])
        added = {"id": "S456", "name": "New journal", "enabled": True, "days": 28}
        desktop = self.client.post("/api/config", json={"journals": [self.journal, added]})
        self.assertEqual(desktop.status_code, 200)
        expected = desktop.get_json()["journals"]
        original = self.csv.read_bytes()
        with patch.object(journallist, "encode", side_effect=AssertionError("unexpected journal write")):
            saved = phone.post("/api/config", json={"new_days": 5})
            self.assertEqual(saved.status_code, 200)
            self.assertEqual(saved.get_json()["journals"], expected)
            backfill = phone.post("/api/backfill", json={"months": 3, "settings": {"new_days": 6}})
            self.assertEqual(backfill.status_code, 200)
            self.assertEqual(backfill.get_json()["settings"]["journals"], expected)
        self.assertEqual(self.csv.read_bytes(), original)
        self.assertEqual(app.load_config()["new_days"], 6)
        self.job.assert_called_once()

    def test_two_devices_keep_independent_changes_and_automatic_lookbacks(self):
        a = dict(self.journal, days=None)
        b = dict(self.journal, id="S2", name="B")
        c = dict(self.journal, id="S3", name="C")
        d = dict(self.journal, id="S4", name="D")
        base = [a, b]
        journallist.write(base)
        phone = app.app.test_client()
        self.assertEqual(self.client.post("/api/config", json={
            "journals_base": base, "journals": [dict(a, days=30), c]}).status_code, 200)
        result = phone.post("/api/config", json={
            "journals_base": base, "journals": [dict(a, enabled=True), b, c, d]})
        self.assertEqual(result.status_code, 200)
        expected = [dict(a, enabled=True, days=30), c, d]
        self.assertEqual(journallist.read(), [dict(j, mode="all") for j in expected])
        self.assertEqual(result.get_json()["journals"], journallist.read())
        self.assertNotIn("journals_base", config_file.read(self.path))

    def test_conflicting_backfill_waits_for_choice_and_rechecks_when_retrying(self):
        old = [self.journal]
        latest = [dict(self.journal, enabled=True)]
        app.save_config({"new_days": 4}, latest)
        before = self.path.read_bytes(), self.csv.read_bytes()
        settings = {"journals_base": old, "journals": [], "new_days": 9}
        response = self.client.post("/api/backfill", json={"settings": settings})
        self.assertEqual(response.status_code, 409)
        self.assertFalse(response.get_json()["started"])
        self.job.assert_not_called()
        self.assertEqual(before, (self.path.read_bytes(), self.csv.read_bytes()))
        plan = response.get_json()["source_merge"]
        self.assertEqual(plan["current"], journallist.read())
        self.assertEqual(plan["rows"][0]["mine"], [])
        self.assertEqual(plan["rows"][0]["saved"], plan["current"])
        # A third device saves a different journal while the user is deciding.
        extra = dict(self.journal, id="S44", name="Added")
        journallist.write(latest + [extra])
        settings.update(journals_base=plan["current"], journals=plan["rows"][0]["mine"])
        retry = self.client.post("/api/backfill", json={"settings": settings})
        self.assertEqual(retry.status_code, 200)
        self.job.assert_called_once()
        self.assertEqual(journallist.read(), [dict(extra, mode="all")])
        self.assertEqual(app.load_config()["new_days"], 9)

    def test_invalid_baseline_cannot_clear_journals(self):
        journallist.write([self.journal])
        res = self.client.post("/api/config", json={"journals": [], "journals_base": [None]})
        self.assertEqual(res.status_code, 400)
        self.assertEqual(journallist.read(), [dict(self.journal, mode="all")])

    def test_failed_setup_does_not_run_follow_up_actions(self):
        app.load_config()
        with patch.object(os, "replace", side_effect=PermissionError):
            result = self.client.post("/api/setup", json={"daily": True, "desktop": True})
        self.assertEqual(result.status_code, 500)
        self.assertIn("error", result.get_json())
        self.assertFalse(app.load_config()["setup_done"])
        self.job.assert_not_called()
        self.task.assert_not_called()
        self.shortcut.assert_not_called()

    def test_failed_save_is_reported_and_can_be_retried(self):
        app.save_config({"smtp_password": "sample secret"})
        journallist.write([])
        before = self.path.read_bytes(), self.csv.read_bytes()
        with patch.object(os, "replace", side_effect=PermissionError("sample secret")):
            result = self.client.post("/api/config", json=self.changes)
        self.assertEqual(result.status_code, 500)
        self.assertNotIn("sample secret", result.get_json()["error"])
        self.assertEqual(before, (self.path.read_bytes(), self.csv.read_bytes()))
        self.assertEqual(self.client.post("/api/config", json=self.changes).status_code, 200)
        self.assertEqual(app.load_config()["smtp_password"], "sample secret")

    def test_bad_input_never_replaces_existing_settings(self):
        app.load_config()
        journallist.write([self.journal])
        before = self.path.read_bytes(), self.csv.read_bytes()
        for invalid in (None, {}, [None], [{"name": "Missing id"}]):
            response = self.client.post("/api/config", json={"journals": invalid})
            self.assertEqual(response.status_code, 400)
            self.assertEqual(before, (self.path.read_bytes(), self.csv.read_bytes()))
        for malformed in ("[]", '{"new_days":'):
            self.path.write_text(malformed, encoding="utf-8")
            self.assertEqual(self.client.post("/api/config", json=self.changes).status_code, 500)
            self.assertEqual(self.path.read_text(encoding="utf-8"), malformed)
            self.assertEqual(self.csv.read_bytes(), before[1])

    def test_legacy_journals_migrate_before_config_update(self):
        app.save_config({"journals": [self.journal]})
        response = self.client.post("/api/config", json={"digest_top_n": 3})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(journallist.read(), [dict(self.journal, mode="all")])
        self.assertNotIn("journals", config_file.read(self.path))

    def test_bad_field_does_not_save_other_changes_or_create_a_profile(self):
        for invalid in ({"categories": [None]}, {"categories": "math.AG"}, {"days_back": []},
                        {"journals_days_back": -1}, {"digest_top_n": 101}, {"new_days": 1.5},
                        {"smtp_port": True}, {"smtp_security": "other"}, {"smtp_password": []},
                        {"email_enabled": "false"}, {"auto_fetch_time": "25:00"},
                        {"journals": [dict(self.journal, days=366)]},
                        {"journals": [dict(self.journal, enabled="no")]}):
            with self.subTest(invalid=invalid):
                result = self.client.post("/api/config", json={**self.changes, **invalid})
                self.assertEqual(result.status_code, 400)
                self.assertIn("error", result.get_json())
        for endpoint in ("/api/config", "/api/setup"):
            result = self.client.post(endpoint, data="{", content_type="application/json")
            self.assertEqual(result.status_code, 400)
        self.assertEqual(list(self.root.iterdir()), [])

    def test_invalid_setup_is_retryable_before_any_side_effects(self):
        body = {"categories": "math.AG, cs.LG", "auto_fetch_time": "8:05", "daily": True}
        for invalid in ({"daily": "false"}, {"categories": []}, {"seeds": {}}, {"auto_fetch_time": "bad"}):
            response = self.client.post("/api/setup", json={**body, **invalid})
            self.assertEqual(response.status_code, 400)
        self.assertFalse(self.path.exists())
        self.task.assert_not_called()
        self.job.assert_not_called()
        with patch.object(app.scheduler, "task_installed", return_value=False):
            self.assertEqual(self.client.post("/api/setup", json=body).status_code, 200)
        self.assertEqual(app.load_config()["categories"], ["math.AG", "cs.LG"])
        self.task.assert_called_once_with("08:05")
        self.job.assert_called_once()

    def test_failed_migration_rolls_back_a_new_csv(self):
        app.save_config({"journals": [self.journal]})
        before = self.path.read_bytes()
        replace = os.replace

        def blocked(source, destination):
            if destination == self.path:
                raise PermissionError()
            return replace(source, destination)

        with patch.object(os, "replace", side_effect=blocked):
            response = self.client.post("/api/config", json={"new_days": 5})
        self.assertEqual(response.status_code, 500)
        self.assertFalse(self.csv.exists())
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(list(self.root.rglob("*.tmp")), [])
