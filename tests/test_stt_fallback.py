"""Tests for offline-first Vosk STT and Google STT fallback in samuel_v4."""

import contextlib
import io
import json
import sys
import types
import unittest
from unittest import mock

from tests.helpers import FakeCommunicate, StopLoop, load_samuel_v4

samuel_v4 = load_samuel_v4()


def _make_fake_pyaudio(open_side_effect=None):
    """Build a minimal pyaudio fake matching the calls made by sensor_loop."""
    fake_stream = mock.Mock(name="audio_stream")

    class FakePyAudio:
        def get_device_count(self):
            return 2

        def get_device_info_by_index(self, idx):
            if idx == 1:
                return {"maxInputChannels": 1, "name": "HDA Intel PCH"}
            return {"maxInputChannels": 0, "name": "HDMI Out"}

        def open(self, **_kwargs):
            if open_side_effect is not None:
                raise open_side_effect
            return fake_stream

    fake_pyaudio = types.ModuleType("pyaudio")
    fake_pyaudio.paInt16 = 8
    fake_pyaudio.PyAudio = FakePyAudio
    return fake_pyaudio, fake_stream


class SensorLoopFallbackTests(unittest.TestCase):
    """Covers offline Vosk selection vs. Google STT fallback in sensor_loop."""

    def setUp(self):
        self.comm = FakeCommunicate()

    def test_uses_offline_vosk_when_model_exists_and_skips_google_fallback(self):
        fake_pyaudio, fake_stream = _make_fake_pyaudio()
        fake_model = object()
        fake_vosk = types.ModuleType("vosk")
        fake_vosk.SetLogLevel = mock.Mock()
        fake_vosk.Model = mock.Mock(return_value=fake_model)

        with (
            mock.patch.dict(
                sys.modules, {"pyaudio": fake_pyaudio, "vosk": fake_vosk}
            ),
            mock.patch.object(samuel_v4.os.path, "exists", return_value=True),
            mock.patch.object(samuel_v4.time, "sleep"),
            mock.patch.object(samuel_v4, "_vosk_loop") as vosk_loop_mock,
            mock.patch.object(samuel_v4, "_google_loop") as google_loop_mock,
        ):
            samuel_v4.sensor_loop(self.comm)

        fake_vosk.SetLogLevel.assert_called_once_with(-1)
        fake_vosk.Model.assert_called_once_with(samuel_v4.VOSK_MODEL_PATH)
        vosk_loop_mock.assert_called_once_with(
            self.comm, fake_stream, fake_model, 44100, 16000, 8192
        )
        google_loop_mock.assert_not_called()
        self.assertIn("Vosk ready — offline STT active.", self.comm.update_log.emitted)
        self.assertIn("STT mode: OFFLINE (Vosk)", self.comm.update_log.emitted)

    def test_falls_back_to_google_stt_when_vosk_model_path_missing(self):
        fake_pyaudio, fake_stream = _make_fake_pyaudio()
        fake_vosk = types.ModuleType("vosk")
        fake_vosk.SetLogLevel = mock.Mock()
        fake_vosk.Model = mock.Mock()

        with (
            mock.patch.dict(
                sys.modules, {"pyaudio": fake_pyaudio, "vosk": fake_vosk}
            ),
            mock.patch.object(samuel_v4.os.path, "exists", return_value=False),
            mock.patch.object(samuel_v4.time, "sleep"),
            mock.patch.object(samuel_v4, "_vosk_loop") as vosk_loop_mock,
            mock.patch.object(samuel_v4, "_google_loop") as google_loop_mock,
        ):
            samuel_v4.sensor_loop(self.comm)

        fake_vosk.Model.assert_not_called()
        vosk_loop_mock.assert_not_called()
        google_loop_mock.assert_called_once()
        self.assertIs(google_loop_mock.call_args.args[0], self.comm)
        self.assertIs(google_loop_mock.call_args.args[1], fake_stream)
        self.assertIn(
            "Vosk model not found — falling back to Google STT.",
            self.comm.update_log.emitted,
        )
        self.assertIn("STT mode: ONLINE (Google)", self.comm.update_log.emitted)

    def test_falls_back_to_google_stt_when_vosk_not_installed(self):
        fake_pyaudio, _ = _make_fake_pyaudio()

        with (
            mock.patch.dict(sys.modules, {"pyaudio": fake_pyaudio, "vosk": None}),
            mock.patch.object(samuel_v4.time, "sleep"),
            mock.patch.object(samuel_v4, "_vosk_loop") as vosk_loop_mock,
            mock.patch.object(samuel_v4, "_google_loop") as google_loop_mock,
        ):
            samuel_v4.sensor_loop(self.comm)

        vosk_loop_mock.assert_not_called()
        google_loop_mock.assert_called_once()
        self.assertIn(
            "Vosk not installed — using Google STT.",
            self.comm.update_log.emitted,
        )
        self.assertIn("STT mode: ONLINE (Google)", self.comm.update_log.emitted)

    def test_mic_open_failure_reports_error_and_does_not_start_stt_loops(self):
        fake_pyaudio, _ = _make_fake_pyaudio(
            open_side_effect=OSError("No default input device available")
        )

        with (
            mock.patch.dict(sys.modules, {"pyaudio": fake_pyaudio, "vosk": None}),
            mock.patch.object(samuel_v4, "_vosk_loop") as vosk_loop_mock,
            mock.patch.object(samuel_v4, "_google_loop") as google_loop_mock,
        ):
            samuel_v4.sensor_loop(self.comm)

        vosk_loop_mock.assert_not_called()
        google_loop_mock.assert_not_called()
        self.assertEqual(self.comm.update_status.emitted, ["ERROR"])
        self.assertTrue(
            any("Mic open failed:" in line for line in self.comm.update_log.emitted)
        )


class VoskLoopRoutingTests(unittest.TestCase):
    """Covers wake-word detection and command dispatch inside _vosk_loop."""

    def setUp(self):
        self.comm = FakeCommunicate()

    def _run_vosk_utterances(self, utterances):
        pcm_chunk = b"\x00\x01" * 32
        stream = mock.Mock()
        stream.read.side_effect = [pcm_chunk] * len(utterances) + [StopLoop()]

        rec = mock.Mock()
        rec.AcceptWaveform.return_value = True
        rec.Result.side_effect = [json.dumps({"text": text}) for text in utterances]

        fake_vosk = types.ModuleType("vosk")
        fake_vosk.KaldiRecognizer = mock.Mock(return_value=rec)

        with (
            mock.patch.dict(sys.modules, {"vosk": fake_vosk}),
            mock.patch.object(samuel_v4, "core_logic") as core_logic_mock,
            self.assertRaises(StopLoop),
        ):
            samuel_v4._vosk_loop(self.comm, stream, object(), 44100, 16000, 8192)

        return core_logic_mock, rec

    def test_wake_word_with_inline_command_dispatches_to_core_logic(self):
        core_logic_mock, rec = self._run_vosk_utterances(["samuel what time is it"])

        core_logic_mock.assert_called_once_with(self.comm, "what time is it")
        rec.Reset.assert_called_once()

    def test_bare_wake_word_prompts_then_routes_followup_utterance(self):
        core_logic_mock, rec = self._run_vosk_utterances(["samuel", "what day is it"])

        self.assertEqual(self.comm.speak.emitted, ["Yes, sir?"])
        core_logic_mock.assert_called_once_with(self.comm, "what day is it")
        self.assertEqual(rec.Reset.call_count, 2)

    def test_utterance_without_wake_word_is_ignored(self):
        core_logic_mock, rec = self._run_vosk_utterances(["hello there"])

        core_logic_mock.assert_not_called()
        rec.Reset.assert_not_called()
        self.assertEqual(self.comm.speak.emitted, [])


class GoogleFallbackLoopTests(unittest.TestCase):
    """Covers Google STT fallback behavior, timeouts, and secret non-leakage."""

    def setUp(self):
        self.comm = FakeCommunicate()

    def test_missing_speech_recognition_logs_clear_message_and_returns(self):
        with mock.patch.dict(sys.modules, {"speech_recognition": None}):
            samuel_v4._google_loop(self.comm, mock.Mock(), mock.Mock(), 44100, 8192)

        self.assertEqual(
            self.comm.update_log.emitted,
            ["speech_recognition not installed. Voice unavailable."],
        )

    def test_google_stt_dispatches_wake_word_command_to_core_logic(self):
        fake_sr = types.ModuleType("speech_recognition")
        fake_recognizer = mock.Mock()
        fake_recognizer.listen.side_effect = [object(), StopLoop()]
        fake_recognizer.recognize_google.return_value = "Samuel Check Battery"

        fake_sr.Recognizer = mock.Mock(return_value=fake_recognizer)
        fake_sr.Microphone = mock.MagicMock()

        with (
            mock.patch.dict(sys.modules, {"speech_recognition": fake_sr}),
            mock.patch.object(samuel_v4, "core_logic") as core_logic_mock,
            self.assertRaises(StopLoop),
        ):
            samuel_v4._google_loop(self.comm, mock.Mock(), mock.Mock(), 44100, 8192)

        fake_recognizer.recognize_google.assert_called_once()
        self.assertEqual(
            fake_recognizer.recognize_google.call_args.kwargs, {"language": "en-NG"}
        )
        core_logic_mock.assert_called_once_with(self.comm, "check battery")
        self.assertIn("Heard: samuel check battery", self.comm.update_log.emitted)

    def test_google_stt_bare_wake_word_prompts_user(self):
        fake_sr = types.ModuleType("speech_recognition")
        fake_recognizer = mock.Mock()
        fake_recognizer.listen.side_effect = [object(), StopLoop()]
        fake_recognizer.recognize_google.return_value = "Samuel"

        fake_sr.Recognizer = mock.Mock(return_value=fake_recognizer)
        fake_sr.Microphone = mock.MagicMock()

        with (
            mock.patch.dict(sys.modules, {"speech_recognition": fake_sr}),
            mock.patch.object(samuel_v4, "core_logic") as core_logic_mock,
            self.assertRaises(StopLoop),
        ):
            samuel_v4._google_loop(self.comm, mock.Mock(), mock.Mock(), 44100, 8192)

        core_logic_mock.assert_not_called()
        self.assertEqual(self.comm.speak.emitted, ["Yes, sir?"])

    def test_google_stt_ignores_utterance_without_wake_word(self):
        fake_sr = types.ModuleType("speech_recognition")
        fake_recognizer = mock.Mock()
        fake_recognizer.listen.side_effect = [object(), StopLoop()]
        fake_recognizer.recognize_google.return_value = "background chatter"

        fake_sr.Recognizer = mock.Mock(return_value=fake_recognizer)
        fake_sr.Microphone = mock.MagicMock()

        with (
            mock.patch.dict(sys.modules, {"speech_recognition": fake_sr}),
            mock.patch.object(samuel_v4, "core_logic") as core_logic_mock,
            self.assertRaises(StopLoop),
        ):
            samuel_v4._google_loop(self.comm, mock.Mock(), mock.Mock(), 44100, 8192)

        core_logic_mock.assert_not_called()
        self.assertEqual(self.comm.speak.emitted, [])

    def test_google_stt_timeout_returns_to_standby_and_never_leaks_secret(self):
        fake_api_key = "AIzaFAKE_GOOGLE_STT_KEY_DO_NOT_LEAK"
        fake_sr = types.ModuleType("speech_recognition")
        fake_recognizer = mock.Mock()
        fake_recognizer.listen.side_effect = [object(), StopLoop()]
        fake_recognizer.recognize_google.side_effect = TimeoutError(
            f"Google Speech endpoint timed out: key={fake_api_key}"
        )

        fake_sr.Recognizer = mock.Mock(return_value=fake_recognizer)
        fake_sr.Microphone = mock.MagicMock()

        stdout_buf, stderr_buf = io.StringIO(), io.StringIO()

        with (
            mock.patch.dict(sys.modules, {"speech_recognition": fake_sr}),
            mock.patch.object(samuel_v4.time, "sleep") as sleep_mock,
            mock.patch.object(samuel_v4, "core_logic") as core_logic_mock,
            contextlib.redirect_stdout(stdout_buf),
            contextlib.redirect_stderr(stderr_buf),
            self.assertRaises(StopLoop),
        ):
            samuel_v4._google_loop(self.comm, mock.Mock(), mock.Mock(), 44100, 8192)

        core_logic_mock.assert_not_called()
        self.assertIn("Standby", self.comm.update_status.emitted)
        sleep_mock.assert_called_once_with(0.3)

        all_outputs = "\n".join(
            self.comm.speak.emitted
            + self.comm.update_log.emitted
            + self.comm.update_status.emitted
            + [stdout_buf.getvalue(), stderr_buf.getvalue()]
        )
        self.assertNotIn(fake_api_key, all_outputs)


if __name__ == "__main__":
    unittest.main()
