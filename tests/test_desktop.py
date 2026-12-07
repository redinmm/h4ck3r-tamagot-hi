"""Тесты переключения веб-оболочки и реального XFCE-стола."""

import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import server  # noqa: E402


class DesktopSessionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.mode_file = root / "session-mode"
        self.switch = root / "tama-session-switch"
        self.switch.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")

    def patched(self, mode_text="web\n", fake_run=None):
        self.mode_file.write_text(mode_text, encoding="utf-8")
        stack = ExitStack()
        stack.enter_context(mock.patch.object(server, "SESSION_MODE_FILE", self.mode_file))
        stack.enter_context(mock.patch.object(server, "SESSION_SWITCH", self.switch))
        stack.enter_context(mock.patch.object(server, "_process_matches", return_value=False))
        if fake_run is not None:
            stack.enter_context(mock.patch.object(server, "run", side_effect=fake_run))
        self.addCleanup(stack.close)
        return stack

    def test_status_reads_web_mode(self):
        self.patched("web\n")
        status = server.desktop_status()
        self.assertEqual(status["mode"], "web")
        self.assertTrue(status["switch_installed"])
        self.assertFalse(status["session_running"])

    def test_status_reads_desktop_mode(self):
        self.patched("desktop\n")
        self.assertEqual(server.desktop_status()["mode"], "desktop")

    def test_switch_writes_mode_and_reports_status(self):
        def fake_switch(command, timeout=20, check=True):
            self.assertEqual(command, [str(self.switch), "desktop"])
            self.mode_file.write_text("desktop\n", encoding="utf-8")
            return "session mode: desktop"

        self.patched("web\n", fake_run=fake_switch)
        result = server.desktop_switch({"mode": "desktop"})
        self.assertEqual(result["mode"], "desktop")
        self.assertEqual(result["output"], "session mode: desktop")
        self.assertEqual(server.desktop_status()["mode"], "desktop")

    def test_switch_rejects_unknown_mode(self):
        self.patched("web\n")
        with self.assertRaises(server.ApiError):
            server.desktop_switch({"mode": "reboot"})


if __name__ == "__main__":
    unittest.main()
