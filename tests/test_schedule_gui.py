"""Local schedule changes, with no writes to the operating system scheduler."""
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import app
import db
import scheduler
import task_permissions


class ScheduleGuiTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.path = root / "config.json"
        stack.enter_context(patch.object(app, "CONFIG_PATH", self.path))
        stack.enter_context(patch.object(db, "DB_PATH", root / "data" / "test.db"))
        stack.enter_context(patch.object(scheduler, "HERE", root / "Test's folder"))
        stack.enter_context(patch.object(scheduler, "WINDOWS", True))
        stack.enter_context(patch.object(task_permissions, "_user_sid", return_value="S-1-5-21-99"))
        self.installed = stack.enter_context(patch.object(scheduler, "task_installed", return_value=True))
        self.run = stack.enter_context(patch.object(task_permissions, "_powershell", return_value=0))
        self.prompt = stack.enter_context(patch.object(task_permissions, "_approved_retry", return_value=0))
        self.client = app.app.test_client()
        self.article = hasattr(scheduler, "OLD_TASK_NAME")
        self.key = "auto_fetch_time" if self.article else "auto_fetch_every_minutes"
        self.before, self.after = ("13:00", "14:15") if self.article else (30, 45)
        app.save_config({self.key: self.before, "new_days": 7})

    def post(self, action="update", **kwargs):
        data = {"action": action, "value": str(self.after), "previous": str(self.before)}
        return self.client.post("/api/schedule/task", json=data, **kwargs)

    def test_normal_change_keeps_limited_account_and_updates_trigger(self):
        response = self.post()
        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(app.load_config()[self.key], self.after)
        self.prompt.assert_not_called()
        script = self.run.call_args.args[0]
        self.assertIn("Set-ScheduledTask", script)
        self.assertIn("Test''s folder", script)
        self.assertIn("-RunLevel Limited", script)
        self.assertIn("S-1-5-21-99", script)
        self.assertIn("14:15" if self.article else "-Minutes 45", script)
        if self.article:
            self.assertIn(scheduler.OLD_TASK_NAME, script)

    def test_decline_and_retry(self):
        original = self.path.read_bytes()
        self.run.return_value = 5
        self.prompt.return_value = 1223
        response = self.post()
        self.assertEqual(response.status_code, 403)
        self.assertIn("canceled", response.json["error"])
        self.assertEqual(self.path.read_bytes(), original)
        self.prompt.assert_called_once_with(self.run.call_args.args[0])
        self.prompt.return_value = 0
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(app.load_config()[self.key], self.after)
        with self.assertRaises(PermissionError):
            scheduler.install_task(self.before)
        self.assertEqual(self.prompt.call_count, 2)

    def test_forwarded_or_other_origin_cannot_prompt(self):
        self.run.return_value = 5
        for headers in ({"X-Forwarded-For": "100.64.1.1"}, {"Origin": "https://example.org"},
                        {"Tailscale-User-Login": "example"}):
            self.assertEqual(self.post(headers=headers).status_code, 403)
        self.prompt.assert_not_called()
        self.assertEqual(app.load_config()[self.key], self.before)

    def test_inactive_schedule_is_opt_in(self):
        self.installed.return_value = False
        self.assertEqual(self.post().status_code, 200)
        self.run.assert_not_called()
        self.assertEqual(app.load_config()[self.key], self.after)
        self.run.return_value = 5
        self.assertEqual(self.post("install").status_code, 200)
        stale = self.post("remove")
        self.assertEqual(stale.status_code, 409)
        self.assertTrue(stale.json["schedule_changed"])
        self.assertEqual(self.prompt.call_count, 1)
        removed = self.client.post("/api/schedule/task", json={"action": "remove", "previous": self.after})
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(self.prompt.call_count, 2)
        self.assertIn("Unregister-ScheduledTask", self.prompt.call_args.args[0])
        self.assertEqual(app.load_config()[self.key], self.after)

    def test_only_access_denied_can_prompt(self):
        for code in (1, 7):
            self.run.return_value = code
            self.assertEqual(self.post().status_code, 500)
        self.prompt.assert_not_called()
        self.assertEqual(app.load_config()[self.key], self.before)

    def test_invalid_stale_and_concurrent_changes(self):
        url = "/api/schedule/task"
        for value in ("", "25:61", "0", "45; exit", None):
            data = {"action": "install", "value": value}
            self.assertEqual(self.client.post(url, json=data).status_code, 400)
        data = {"action": "update", "previous": "old", "value": self.after}
        self.assertEqual(self.client.post(url, json=data).status_code, 409)
        with task_permissions.interactive(True):
            self.assertIn("pending", self.post().json["error"])
        self.run.assert_not_called()
        self.prompt.assert_not_called()

    def test_other_settings_changed_during_prompt_are_preserved(self):
        self.run.return_value = 5

        def approve(command):
            app.save_config({**app.load_config(), "new_days": 10})
            return 0

        self.prompt.side_effect = approve
        self.assertEqual(self.post().status_code, 200)
        self.assertEqual(app.load_config()["new_days"], 10)

    def test_first_run_reports_declined_installation(self):
        self.installed.return_value = False
        self.run.return_value = 5
        self.prompt.return_value = 1223
        data = ({"daily": True, self.key: self.after} if self.article else
                {"auto": True, "minutes": self.after})
        with patch.object(app, "_reserve_download", return_value=True), patch.object(app, "start_job"):
            response = self.client.post("/api/setup", json=data)
        self.assertEqual(response.status_code, 200, response.data)
        self.assertIn("canceled", response.json["schedule_error"])
        self.prompt.assert_called_once()

    def test_cron_does_not_invoke_powershell(self):
        with patch.object(scheduler, "WINDOWS", False), patch.object(
            scheduler, "_install_cron", return_value="Installed"
        ) as cron:
            self.assertEqual(self.post().status_code, 200)
            cron.assert_called_once_with(self.after)
        self.run.assert_not_called()
        self.prompt.assert_not_called()
