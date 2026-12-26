"""Tray commands and server restart without a desktop, network, or real child process."""
import sys
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import app
import radar_server
import tray


class RestartTests(unittest.TestCase):
    def setUp(self):
        self.pending = threading.Event()
        event = patch.object(radar_server, "restart_requested", self.pending)
        event.start()
        self.addCleanup(event.stop)

    def test_tray_open_requests_a_fetch_before_showing_the_page(self):
        class Menu(list):
            SEPARATOR = None

            def __init__(self, *items):
                super().__init__(items)

        icon = Mock()
        ui = SimpleNamespace(Icon=Mock(return_value=icon), Menu=Menu,
                             MenuItem=lambda text, action, default=False: (text, action, default))
        with patch.dict(sys.modules, {"pystray": ui, "PIL": SimpleNamespace(Image=Mock())}), \
                patch.object(threading.Thread, "start"), patch.object(app, "tray_text", return_value="Radar"), \
                patch.object(tray.webbrowser, "open") as browser, patch.object(app, "start_job") as job, \
                patch.object(app, "status", {"running": False}), \
                patch.object(app, "load_config", return_value={"setup_done": True, "fetch_on_start": False}) as config, \
                patch.object(tray.os, "_exit") as leave, patch.multiple(tray, _icon=None, _stop_refresh=None):
            self.assertTrue(app.show_tray())
            menu = ui.Icon.call_args.kwargs["menu"]
            self.assertEqual([item[0] for item in menu if item],
                             ["Open Article Radar", "Restart", "Quit (until next sign-in)"])
            self.assertTrue(menu[0][2])
            job.assert_not_called()
            browser.side_effect = lambda url: job.assert_called_once_with(app.run_update_locked)
            menu[0][1](icon, None)
            browser.assert_called_once_with("http://127.0.0.1:5000")
            self.assertFalse(self.pending.is_set())
            # Opening always works, including during a download, setup, or a read error.
            app.status["running"] = True
            menu[0][1](icon, None)
            app.status["running"] = False
            with patch.object(app, "needs_setup", return_value=True):
                menu[0][1](icon, None)
            config.side_effect = OSError("private detail")
            menu[0][1](icon, None)
            self.assertNotIn("private detail", app.status["error"])
            config.side_effect = None
            menu[1][1](icon, None)
            self.assertTrue(self.pending.is_set())
            menu[0][1](icon, None)  # a restart is pending
            job.assert_called_once_with(app.run_update_locked)
            self.assertEqual(browser.call_count, 5)
            leave.assert_not_called()
            stopped = tray._stop_refresh
            menu[-1][1](icon, None)
            self.assertTrue(stopped.is_set())
            icon.stop.assert_called_once()
            leave.assert_called_once_with(0)

    def test_relaunch_preserves_interpreter_and_mode_without_extra_browser_tabs(self):
        script = Path(app.__file__).resolve()
        for args in ([], ["--server"], ["--no-browser"]):
            with self.subTest(args=args), patch.object(sys, "argv", ["app.py", *args]), \
                    patch.object(radar_server.subprocess, "Popen") as start:
                radar_server.launch_replacement()
                self.assertEqual(start.call_args.args[0], [sys.executable, str(script), *(args or ["--no-browser"])])
                self.assertEqual(start.call_args.kwargs["cwd"], script.parent)
                self.assertTrue(start.call_args.kwargs["close_fds"])

    def test_repeat_clicks_wait_for_the_download_and_release_the_port_first(self):
        status = {"running": True}
        events = []
        self.pending.set()

        def complete_job():
            self.pending.set()
            status["running"] = False
            events.append("done")

        with patch.object(radar_server, "make_server") as make, \
                patch.object(radar_server, "launch_replacement", side_effect=lambda: events.append("launch")):
            server = make.return_value
            server.__enter__.return_value.handle_request.side_effect = complete_job
            server.__exit__.side_effect = lambda *args: events.append("closed")
            radar_server.serve(app.app, 12345, status)
            self.assertEqual(make.call_args.args[:2], ("127.0.0.1", 12345))
            self.assertTrue(make.call_args.kwargs["threaded"])
        self.assertEqual(events, ["done", "closed", "launch"])

    def test_failed_launch_resumes_serving_and_can_be_retried(self):
        status = {}
        self.pending.set()
        with patch.object(radar_server, "make_server") as make, \
                patch.object(radar_server, "launch_replacement", side_effect=[OSError(), None]) as launch:
            make.return_value.__enter__.return_value.handle_request.side_effect = self.pending.set
            radar_server.serve(app.app, 12345, status)
            self.assertIn("Could not restart", status["error"])
            self.assertEqual(make.call_count, 2)
            self.assertEqual(launch.call_count, 2)
