"""Exercise settings replacement without a running server or a real profile."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import config_file


class ConfigFileTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.path = self.root / "config.json"
        self.csv = self.root / "data" / "journals.csv"
        self.old = {"new_days": 7, "auto_fetch_time": "12:00", "smtp_password": "sample"}
        self.new = {"new_days": 2, "auto_fetch_time": "09:00", "smtp_user": "café"}

    def assert_clean(self):
        self.assertEqual(list(self.root.rglob("*.tmp")), [])

    def test_interrupted_first_write_can_be_retried(self):
        with patch.object(os, "fsync", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                config_file.write(self.path, self.old)
        self.assertFalse(self.path.exists())
        self.assert_clean()
        config_file.write(self.path, self.new)
        self.assertEqual(config_file.read(self.path), self.new)

    def test_old_file_remains_readable_until_complete_replacement(self):
        config_file.write(self.path, self.old)
        replace = os.replace

        def inspect(src, dst):
            self.assertEqual(src.parent, self.path.parent)
            self.assertEqual(dst, self.path)
            self.assertEqual(config_file.read(self.path), self.old)
            self.assertEqual(config_file.read(src), self.new)
            replace(src, dst)

        with patch.object(os, "replace", side_effect=inspect) as publish:
            config_file.write(self.path, self.new)
            publish.assert_called_once()
        self.assertEqual(config_file.read(self.path), self.new)
        self.assert_clean()

    def test_failures_preserve_existing_settings(self):
        self.path.write_text(json.dumps(self.old), encoding="utf-8-sig")
        previous = self.path.read_bytes()
        for operation in ("fsync", "replace"):
            with self.subTest(operation=operation), patch.object(os, operation, side_effect=OSError):
                with self.assertRaises(OSError):
                    config_file.write(self.path, self.new)
                self.assertEqual(self.path.read_bytes(), previous)
                self.assert_clean()
        with self.assertRaises(TypeError):
            config_file.write(self.path, {"new_days": object()})
        self.assertEqual(config_file.read(self.path), self.old)

    def test_failed_csv_or_config_rename_preserves_both_files(self):
        config_file.write(self.path, self.old, (self.csv, b"old"))
        replace = os.replace

        def blocked(src, dst):
            if dst == locked:
                raise PermissionError("locked")
            replace(src, dst)

        for locked in (self.csv, self.path):
            with self.subTest(locked=locked), patch.object(os, "replace", side_effect=blocked):
                with self.assertRaises(PermissionError):
                    config_file.write(self.path, self.new, (self.csv, b"new"))
                self.assertEqual(config_file.read(self.path), self.old)
                self.assertEqual(self.csv.read_bytes(), b"old")
                self.assert_clean()

    def test_interrupt_before_csv_is_ready_publishes_neither(self):
        config_file.write(self.path, self.old, (self.csv, b"old"))
        with patch.object(os, "fsync", side_effect=[None, KeyboardInterrupt()]):
            with self.assertRaises(KeyboardInterrupt):
                config_file.write(self.path, self.new, (self.csv, b"new"))
        self.assertEqual(config_file.read(self.path), self.old)
        self.assertEqual(self.csv.read_bytes(), b"old")
        self.assert_clean()

    def test_interrupt_during_config_publish_restores_csv_without_new_writes(self):
        config_file.write(self.path, self.old, (self.csv, b"old"))
        replace = os.replace

        def interrupted(src, dst):
            if dst == self.path:
                self.assertEqual(self.csv.read_bytes(), b"new")
                raise KeyboardInterrupt()
            return replace(src, dst)

        with patch.object(os, "replace", side_effect=interrupted):
            with self.assertRaises(KeyboardInterrupt):
                config_file.write(self.path, self.new, (self.csv, b"new"))
        self.assertEqual(config_file.read(self.path), self.old)
        self.assertEqual(self.csv.read_bytes(), b"old")
        self.assert_clean()

    @unittest.skipUnless(os.name == "posix", "POSIX symlinks and permissions")
    def test_preserves_symlink_and_keeps_settings_private(self):
        target = self.root / "private" / "custom.json"
        self.path.symlink_to(target)
        config_file.write(self.path, self.new)
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(config_file.read(target), self.new)
        self.assertEqual(target.stat().st_mode & 0o077, 0)
        self.assert_clean()
