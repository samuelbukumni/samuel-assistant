"""Tests for intent classification and fallback behavior in samuel_v4.core_logic."""

import contextlib
import io
import os
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests.helpers import FakeCommunicate, load_samuel_v4

samuel_v4 = load_samuel_v4()


class CoreLogicIntentTests(unittest.TestCase):
    """Covers current keyword-based intent routing in samuel_v4.core_logic."""

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.notes_dir = os.path.join(self.tmpdir.name, "notes")
        self.notes_file = os.path.join(self.notes_dir, "study_notes.md")
        self.log_file = os.path.join(self.notes_dir, "command_log.txt")
        self.screen_dir = os.path.join(self.tmpdir.name, "screens")

        self.comm = FakeCommunicate()
        self.patches = [
            mock.patch.object(samuel_v4, "NOTES_DIR", self.notes_dir),
            mock.patch.object(samuel_v4, "NOTES_FILE", self.notes_file),
            mock.patch.object(samuel_v4, "LOG_FILE", self.log_file),
            mock.patch.object(samuel_v4, "SCREEN_DIR", self.screen_dir),
        ]
        for patcher in self.patches:
            patcher.start()

    def tearDown(self):
        for patcher in reversed(self.patches):
            patcher.stop()
        self.tmpdir.cleanup()

    def _read_if_exists(self, path):
        if not os.path.exists(path):
            return ""
        with open(path, encoding="utf-8") as fh:
            return fh.read()

    # ── Local intents stay strictly local ───────────────────────

    def test_empty_input_is_ignored_without_side_effects(self):
        with mock.patch.object(samuel_v4.subprocess, "Popen") as popen_mock:
            samuel_v4.core_logic(self.comm, "")

        self.assertEqual(self.comm.speak.emitted, [])
        self.assertEqual(self.comm.update_log.emitted, [])
        self.assertEqual(self.comm.update_status.emitted, [])
        self.assertFalse(os.path.exists(self.log_file))
        popen_mock.assert_not_called()

    def test_time_intent_stays_local_and_never_calls_external_services(self):
        fake_wiki = types.ModuleType("wikipedia")
        fake_wiki.summary = mock.Mock()

        with (
            mock.patch.dict(sys.modules, {"wikipedia": fake_wiki}),
            mock.patch.object(samuel_v4.subprocess, "Popen") as popen_mock,
        ):
            samuel_v4.core_logic(self.comm, "  What TIME is it  ")

        self.assertEqual(self.comm.update_status.emitted, ["Speaking"])
        self.assertEqual(len(self.comm.speak.emitted), 1)
        self.assertTrue(self.comm.speak.emitted[0].startswith("The time is "))
        self.assertTrue(self.comm.speak.emitted[0].endswith(", sir."))
        self.assertIn("CMD → what time is it", self.comm.update_log.emitted)
        self.assertIn("what time is it", self._read_if_exists(self.log_file))
        fake_wiki.summary.assert_not_called()
        popen_mock.assert_not_called()

    def test_date_intent_stays_local(self):
        fake_wiki = types.ModuleType("wikipedia")
        fake_wiki.summary = mock.Mock()

        with (
            mock.patch.dict(sys.modules, {"wikipedia": fake_wiki}),
            mock.patch.object(samuel_v4.subprocess, "Popen") as popen_mock,
        ):
            samuel_v4.core_logic(self.comm, "what day is it")

        self.assertEqual(len(self.comm.speak.emitted), 1)
        self.assertTrue(self.comm.speak.emitted[0].startswith("Today is "))
        fake_wiki.summary.assert_not_called()
        popen_mock.assert_not_called()

    def test_battery_intent_reports_psutil_reading_locally(self):
        fake_psutil = types.ModuleType("psutil")
        fake_psutil.sensors_battery = mock.Mock(
            return_value=types.SimpleNamespace(percent=78.4, power_plugged=True)
        )

        with mock.patch.dict(sys.modules, {"psutil": fake_psutil}):
            samuel_v4.core_logic(self.comm, "check battery")

        self.assertEqual(
            self.comm.speak.emitted,
            ["Power level at 78 percent, charging."],
        )

    def test_battery_intent_falls_back_to_linux_sysfs_when_psutil_returns_none(self):
        fake_psutil = types.ModuleType("psutil")
        fake_psutil.sensors_battery = mock.Mock(return_value=None)
        real_open = open

        def fake_open(path, *args, **kwargs):
            if path == "/sys/class/power_supply/BAT0/capacity":
                return io.StringIO("64\n")
            return real_open(path, *args, **kwargs)

        with (
            mock.patch.dict(sys.modules, {"psutil": fake_psutil}),
            mock.patch("builtins.open", side_effect=fake_open),
        ):
            samuel_v4.core_logic(self.comm, "check power")

        self.assertEqual(self.comm.speak.emitted, ["Battery at 64 percent."])

    def test_battery_sensor_failure_degrades_gracefully_without_leaking_secret(self):
        fake_secret = "FAKE_SENSOR_TOKEN_DO_NOT_LEAK_123"
        fake_psutil = types.ModuleType("psutil")
        fake_psutil.sensors_battery = mock.Mock(
            side_effect=RuntimeError(f"sensor auth failed token={fake_secret}")
        )
        stdout_buf, stderr_buf = io.StringIO(), io.StringIO()

        with (
            mock.patch.dict(sys.modules, {"psutil": fake_psutil}),
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            samuel_v4.core_logic(self.comm, "battery status")

        self.assertEqual(self.comm.speak.emitted, ["Power sensor unavailable."])
        all_outputs = "\n".join(
            self.comm.speak.emitted
            + self.comm.update_log.emitted
            + self.comm.update_status.emitted
            + [
                stdout_buf.getvalue(),
                stderr_buf.getvalue(),
                self._read_if_exists(self.log_file),
            ]
        )
        self.assertNotIn(fake_secret, all_outputs)

    def test_system_info_intent_reads_local_psutil_metrics(self):
        fake_psutil = types.ModuleType("psutil")
        fake_psutil.cpu_percent = mock.Mock(return_value=42.6)
        fake_psutil.virtual_memory = mock.Mock(
            return_value=types.SimpleNamespace(
                used=1536 * 1024 * 1024,
                total=4096 * 1024 * 1024,
            )
        )

        with mock.patch.dict(sys.modules, {"psutil": fake_psutil}):
            samuel_v4.core_logic(self.comm, "show cpu and ram specs")

        self.assertEqual(
            self.comm.speak.emitted,
            ["CPU at 43 percent. RAM usage 1536 of 4096 megabytes."],
        )
        self.assertIn("CPU:42.6%  RAM:1536/4096MB", self.comm.update_log.emitted)

    def test_notes_intent_saves_content_locally(self):
        samuel_v4.core_logic(self.comm, "samuel remember buy AA batteries")

        self.assertEqual(self.comm.speak.emitted, ["Note saved, sir."])
        self.assertIn("Note → buy aa batteries", self.comm.update_log.emitted)
        self.assertIn("buy aa batteries", self._read_if_exists(self.notes_file))

    def test_notes_intent_prompts_when_content_is_empty(self):
        samuel_v4.core_logic(self.comm, "samuel note")

        self.assertEqual(self.comm.speak.emitted, ["What would you like me to note?"])
        self.assertFalse(os.path.exists(self.notes_file))

    def test_joke_intent_stays_local(self):
        fake_wiki = types.ModuleType("wikipedia")
        fake_wiki.summary = mock.Mock()

        with (
            mock.patch.dict(sys.modules, {"wikipedia": fake_wiki}),
            mock.patch.object(samuel_v4.subprocess, "Popen") as popen_mock,
        ):
            samuel_v4.core_logic(self.comm, "tell me a joke")

        self.assertEqual(len(self.comm.speak.emitted), 1)
        self.assertGreater(len(self.comm.speak.emitted[0]), 10)
        fake_wiki.summary.assert_not_called()
        popen_mock.assert_not_called()

    # ── Online Wikipedia lookup & failure/timeout handling ──────

    def test_wikipedia_intent_calls_wikipedia_and_saves_study_note(self):
        long_summary = "Ada Lovelace was an English mathematician. " * 10
        fake_wiki = types.ModuleType("wikipedia")
        fake_wiki.summary = mock.Mock(return_value=long_summary)

        with mock.patch.dict(sys.modules, {"wikipedia": fake_wiki}):
            samuel_v4.core_logic(self.comm, "samuel who is Ada Lovelace")

        fake_wiki.summary.assert_called_once_with(
            "ada lovelace", sentences=2, auto_suggest=False
        )
        self.assertEqual(self.comm.update_status.emitted, ["Searching"])
        self.assertIn("Searching: ada lovelace", self.comm.update_log.emitted)
        self.assertIn("Saved to study notes.", self.comm.update_log.emitted)
        self.assertEqual(
            self.comm.speak.emitted,
            [f"According to records: {long_summary[:300]}"],
        )
        saved_notes = self._read_if_exists(self.notes_file)
        self.assertIn("## ada lovelace", saved_notes)
        self.assertIn(long_summary, saved_notes)

    def test_wikipedia_intent_with_empty_term_prompts_without_network_call(self):
        fake_wiki = types.ModuleType("wikipedia")
        fake_wiki.summary = mock.Mock()

        with mock.patch.dict(sys.modules, {"wikipedia": fake_wiki}):
            samuel_v4.core_logic(self.comm, "samuel wikipedia")

        self.assertEqual(
            self.comm.speak.emitted,
            ["What would you like me to search for?"],
        )
        fake_wiki.summary.assert_not_called()

    def test_wikipedia_timeout_degrades_gracefully_and_never_leaks_secret(self):
        fake_api_key = "sk-fake-test-api-key-999999"
        fake_wiki = types.ModuleType("wikipedia")
        fake_wiki.summary = mock.Mock(
            side_effect=TimeoutError(
                f"HTTPSConnectionPool timed out with Authorization: Bearer {fake_api_key}"
            )
        )
        stdout_buf, stderr_buf = io.StringIO(), io.StringIO()

        with (
            mock.patch.dict(sys.modules, {"wikipedia": fake_wiki}),
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            samuel_v4.core_logic(self.comm, "what is quantum computing")

        fake_wiki.summary.assert_called_once_with(
            "quantum computing", sentences=2, auto_suggest=False
        )
        self.assertEqual(
            self.comm.speak.emitted,
            ["No record found for quantum computing."],
        )
        self.assertFalse(os.path.exists(self.notes_file))

        all_outputs = "\n".join(
            self.comm.speak.emitted
            + self.comm.update_log.emitted
            + self.comm.update_status.emitted
            + [
                stdout_buf.getvalue(),
                stderr_buf.getvalue(),
                self._read_if_exists(self.log_file),
            ]
        )
        self.assertNotIn(fake_api_key, all_outputs)

    def test_wikipedia_network_error_degrades_gracefully_and_never_leaks_secret(self):
        fake_token = "ghp_FAKE_TOKEN_SHOULD_NEVER_APPEAR"
        fake_wiki = types.ModuleType("wikipedia")
        fake_wiki.summary = mock.Mock(
            side_effect=ConnectionError(f"503 upstream failed api_key={fake_token}")
        )
        stdout_buf, stderr_buf = io.StringIO(), io.StringIO()

        with (
            mock.patch.dict(sys.modules, {"wikipedia": fake_wiki}),
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
        ):
            samuel_v4.core_logic(self.comm, "tell me about Alan Turing")

        self.assertEqual(
            self.comm.speak.emitted,
            ["No record found for alan turing."],
        )
        all_outputs = "\n".join(
            self.comm.speak.emitted
            + self.comm.update_log.emitted
            + self.comm.update_status.emitted
            + [
                stdout_buf.getvalue(),
                stderr_buf.getvalue(),
                self._read_if_exists(self.log_file),
            ]
        )
        self.assertNotIn(fake_token, all_outputs)

    # ── Browser intents (mocked subprocess) ─────────────────────

    def test_google_intent_opens_expected_search_url_on_linux(self):
        with (
            mock.patch.object(samuel_v4, "IS_LINUX", True),
            mock.patch.object(samuel_v4, "IS_WINDOWS", False),
            mock.patch.object(samuel_v4.subprocess, "Popen") as popen_mock,
        ):
            samuel_v4.core_logic(self.comm, "google python unittest")

        popen_mock.assert_called_once_with(
            ["xdg-open", "https://www.google.com/search?q=python+unittest"],
            shell=False,
        )
        self.assertEqual(
            self.comm.speak.emitted,
            ["Searching Google for python unittest."],
        )

    def test_youtube_intent_opens_expected_search_url_on_linux(self):
        with (
            mock.patch.object(samuel_v4, "IS_LINUX", True),
            mock.patch.object(samuel_v4, "IS_WINDOWS", False),
            mock.patch.object(samuel_v4.subprocess, "Popen") as popen_mock,
        ):
            samuel_v4.core_logic(self.comm, "youtube lofi beats")

        popen_mock.assert_called_once_with(
            ["xdg-open", "https://www.youtube.com/results?search_query=lofi+beats"],
            shell=False,
        )
        self.assertEqual(
            self.comm.speak.emitted,
            ["Opening YouTube for lofi beats."],
        )

    # ── Unrecognized intent fallback (no cloud NLU exists yet) ──

    def test_unrecognized_intent_logs_not_recognized_and_returns_to_standby(self):
        fake_wiki = types.ModuleType("wikipedia")
        fake_wiki.summary = mock.Mock()

        with (
            mock.patch.dict(sys.modules, {"wikipedia": fake_wiki}),
            mock.patch.object(samuel_v4.subprocess, "Popen") as popen_mock,
        ):
            samuel_v4.core_logic(self.comm, "translate hello to french")

        self.assertEqual(
            self.comm.update_log.emitted,
            ["CMD → translate hello to french", "Command not recognized."],
        )
        self.assertEqual(self.comm.update_status.emitted, ["Standby"])
        self.assertEqual(self.comm.speak.emitted, [])
        fake_wiki.summary.assert_not_called()
        popen_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
