"""Check launcher decisions without touching the actual environment or accessing the network."""
import subprocess
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import call, patch

import env_setup


class EnvironmentSetupTests(unittest.TestCase):
    def setUp(self):
        stack = ExitStack()
        self.addCleanup(stack.close)
        root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        self.site = root / "site-packages"
        self.site.mkdir()
        self.requirements = root / "requirements.txt"
        self.requirements.write_bytes(b"flask>=2.0\n")
        self.stamp = root / "stamp"
        self.python = SimpleNamespace(prefix=str(root), base_prefix="base", executable="python",
                                      implementation=sys.implementation, platform="win32")
        stack.enter_context(patch.multiple(env_setup, REQUIREMENTS=self.requirements,
                                           STAMP=self.stamp, sys=self.python))
        stack.enter_context(patch.object(env_setup.sysconfig, "get_path", return_value=str(self.site)))
        self.installed = {"pip", "flask"}
        stack.enter_context(patch.object(env_setup, "_available", side_effect=self.installed.__contains__))
        self.run = stack.enter_context(patch.object(env_setup.subprocess, "run"))
        stack.enter_context(patch("builtins.print"))
        self.install = call(["python", "-m", "pip", "install", "-r", str(self.requirements)], check=True)

    def test_first_start_installs_once_and_only_content_changes_trigger_setup(self):
        env_setup.ensure_environment()
        self.assertEqual(self.run.call_args_list, [self.install])
        self.requirements.touch()
        env_setup.ensure_environment()
        self.assertEqual(self.run.call_count, 1)
        self.requirements.write_bytes(b"flask>=3.0\n")
        env_setup.ensure_environment()
        self.assertEqual(self.run.call_args_list, [self.install, self.install])

    def test_failed_installation_cannot_leave_a_valid_stamp(self):
        env_setup.ensure_environment()
        self.requirements.write_bytes(b"flask>=3.0\n")
        self.run.side_effect = subprocess.CalledProcessError(1, ["pip"])
        with self.assertRaises(subprocess.CalledProcessError):
            env_setup.ensure_environment()
        self.assertFalse(self.stamp.exists())
        self.run.side_effect = None
        env_setup.ensure_environment()
        self.assertTrue(self.stamp.exists())

    def test_removed_distribution_triggers_installation_even_if_imports_are_present(self):
        metadata = self.site / "dependency-1.0.dist-info"
        metadata.mkdir()
        env_setup.ensure_environment()
        metadata.rmdir()
        env_setup.ensure_environment()
        self.assertEqual(self.run.call_args_list, [self.install, self.install])

    def test_article_requirements_are_checked_without_loading_the_model(self):
        contents = Path(env_setup.__file__).with_name("requirements.txt").read_bytes()
        self.requirements.write_bytes(contents)
        expected = {"arxiv", "flask", "numpy", "sklearn", "torch", "sentence_transformers",
                    "huggingface_hub", "pystray"}
        self.installed.update(expected)
        env_setup.ensure_environment()
        self.run.reset_mock()
        env_setup._available.reset_mock()
        env_setup.ensure_environment()
        self.run.assert_not_called()
        checked = {c.args[0] for c in env_setup._available.call_args_list}
        self.assertEqual(checked, expected | {"pip"})

    def test_unrepaired_module_blocks_start_and_retries_next_time(self):
        self.requirements.write_bytes(b"arxiv\n")
        with patch("importlib.metadata.version", return_value="2.1.0"):
            with self.assertRaisesRegex(RuntimeError, "arxiv"):
                env_setup.ensure_environment()
        self.assertFalse(self.stamp.exists())
        self.installed.add("arxiv")
        self.run.reset_mock()
        env_setup.ensure_environment()
        self.run.assert_called_once_with(*self.install.args, **self.install.kwargs)
        self.assertTrue(self.stamp.exists())

    def test_missing_pip_is_repaired_before_installation(self):
        env_setup.ensure_environment()
        self.installed.remove("pip")
        self.run.reset_mock()
        self.run.side_effect = lambda *args, **kwargs: self.installed.add("pip")
        env_setup.ensure_environment()
        self.assertEqual(self.run.call_args_list, [
            call(["python", "-m", "ensurepip", "--upgrade"], check=True), self.install])

    def test_missing_module_with_leftover_metadata_is_repaired_individually(self):
        env_setup.ensure_environment()
        self.run.reset_mock()
        self.installed.remove("flask")

        def repair(command, **kwargs):
            if "--force-reinstall" in command:
                self.installed.add("flask")

        self.run.side_effect = repair
        with patch("importlib.metadata.version", return_value="3.1.0"):
            env_setup.ensure_environment()
        self.assertEqual(self.run.call_args_list, [
            self.install,
            call(["python", "-m", "pip", "install", "--force-reinstall", "--no-deps", "flask==3.1.0"], check=True)])
        env_setup.ensure_environment()
        self.assertEqual(self.run.call_count, 2)

    def test_linux_uses_cpu_torch_and_respects_the_requirement(self):
        self.python.platform = "linux"
        self.requirements.write_bytes(b"torch>=2.5 # CPU build\n")
        self.run.side_effect = lambda *args, **kwargs: self.installed.add("torch")
        env_setup.ensure_environment()
        env_setup.ensure_environment()
        self.assertEqual(self.run.call_args_list, [
            call(["python", "-m", "pip", "install", "torch>=2.5", "--index-url", env_setup.CPU_INDEX], check=True),
            self.install])

    def test_base_python_is_never_modified(self):
        self.python.prefix = self.python.base_prefix
        with self.assertRaises(RuntimeError):
            env_setup.ensure_environment()
        self.run.assert_not_called()
        self.assertFalse(self.stamp.exists())
