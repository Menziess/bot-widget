"""Push-to-talk: a recorded WAV becomes text sent to the bot, a failed transcription sends
nothing, and typed input is unchanged. The transcriber and recorder are faked; no microphone
or speech model is needed."""

import os
import subprocess
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from botwidget import speech


class PureSpeech(unittest.TestCase):
    def test_accepts_audio_reads_only_a_bool_modality(self):
        """Should say whether /props modalities name audio, and stay unknown when they do not."""
        self.assertIs(speech.accepts_audio({"modalities": {"audio": True}}), True)
        self.assertIs(speech.accepts_audio({"modalities": {"audio": False}}), False)
        self.assertIsNone(speech.accepts_audio({"modalities": {"vision": True}}))
        self.assertIsNone(speech.accepts_audio({}))
        self.assertIsNone(speech.accepts_audio(None))

    def test_word_error_counts_substitutions_insertions_and_deletions(self):
        """Should be 0 for the same words and one error per changed word."""
        self.assertEqual(speech.word_error_rate("open de deur", "open de deur"), 0.0)
        self.assertAlmostEqual(speech.word_error_rate("open de deur", "open het deur"), 1 / 3)
        self.assertEqual(speech.word_error_rate("", ""), 0.0)
        self.assertEqual(speech.word_error_rate("", "extra"), 1.0)
        self.assertAlmostEqual(
            speech.mean_word_error([("open de deur", "open de deur"), ("open de deur", "open het deur")]), 1 / 6)

    def test_parse_keeps_timestamped_lines_and_drops_init_logs(self):
        """Should keep the transcript and drop whisper init lines."""
        out = ("whisper_init: load_backend: loaded\n"
               "[00:00:00.000 --> 00:00:02.000]   Hallo, open de deur.\n"
               "[00:00:02.000 --> 00:00:03.500] Please close it.\n")
        self.assertEqual(speech.parse_whisper_output(out), "Hallo, open de deur. Please close it.")

    def test_recorder_prefers_pw_record_and_argv_is_mono_16k(self):
        """Should pick pw-record first and ask for a mono 16 kHz WAV."""
        found = speech.find_recorder(which=lambda name: f"/usr/bin/{name}")
        self.assertEqual(found, "/usr/bin/pw-record")
        self.assertEqual(speech.recorder_argv("/usr/bin/pw-record", "/tmp/x.wav"),
                         ["/usr/bin/pw-record", "--rate", "16000", "--channels", "1", "--format", "s16", "/tmp/x.wav"])
        self.assertIn("-t", speech.recorder_argv("/usr/bin/arecord", "/tmp/x.wav"))

    def test_transcribe_runs_whisper_cli_and_returns_the_text(self):
        """Should pass the model and language, and return the parsed transcript."""
        with tempfile.NamedTemporaryFile(suffix=".bin") as model:
            seen = {}
            def runner(argv, timeout):
                seen["argv"] = argv
                return SimpleNamespace(returncode=0, stdout="[00:00:00.000 --> 00:00:01.000] Open de deur.")
            text = speech.transcribe_wav("/tmp/x.wav", executable="/usr/bin/whisper-cli", model=model.name,
                                         language="nl", runner=runner)
        self.assertEqual(text, "Open de deur.")
        self.assertEqual(seen["argv"], ["/usr/bin/whisper-cli", "-m", model.name, "-f", "/tmp/x.wav", "-l", "nl"])

    def test_transcribe_without_a_cli_or_model_says_so(self):
        """Should name the missing piece instead of sending anything."""
        with mock.patch.object(speech, "find_whisper_cli", return_value=None):
            with self.assertRaisesRegex(speech.SpeechError, "whisper-cli not found"):
                speech.transcribe_wav("/tmp/x.wav", model="/tmp/model.bin")
        with self.assertRaisesRegex(speech.SpeechError, "Speech model not found"):
            speech.transcribe_wav("/tmp/x.wav", executable="/usr/bin/whisper-cli", model="/tmp/no-such-model.bin")

    def test_transcribe_failure_and_silence_send_nothing(self):
        """Should turn a bad exit, a timeout, and an empty transcript into a SpeechError."""
        with tempfile.NamedTemporaryFile(suffix=".bin") as model:
            def failing(argv, timeout):
                return SimpleNamespace(returncode=1, stderr="bad model\n")
            with self.assertRaisesRegex(speech.SpeechError, "Transcription failed"):
                speech.transcribe_wav("/tmp/x.wav", executable="w", model=model.name, runner=failing)
            def silent(argv, timeout):
                return SimpleNamespace(returncode=0, stdout="whisper_init: load\n")
            with self.assertRaisesRegex(speech.SpeechError, "Nothing heard"):
                speech.transcribe_wav("/tmp/x.wav", executable="w", model=model.name, runner=silent)
            def slow(argv, timeout):
                raise subprocess.TimeoutExpired(argv, timeout)
            with self.assertRaisesRegex(speech.SpeechError, "timed out"):
                speech.transcribe_wav("/tmp/x.wav", executable="w", model=model.name, runner=slow)

    @unittest.skipIf(os.name == "nt", "Windows has no process groups to signal")
    def test_recorder_stop_asks_the_group_to_finish(self):
        """Should SIGINT the recorder's group, not only the one process."""
        proc = mock.Mock()
        proc.poll.return_value = None
        proc.wait.return_value = None
        proc.pid = 4242
        recorder = speech.Recorder(executable="/usr/bin/pw-record", popen=lambda *a, **k: proc)
        recorder.start("/tmp/x.wav")
        with mock.patch.object(speech.os, "killpg") as killpg:
            recorder.stop()
        killpg.assert_called_once_with(4242, speech.signal.SIGINT)
        proc.wait.assert_called_once()


class FakeFace:
    def __init__(self):
        self.agent_id = "test"
        self.prompt_history = lambda: []
        self.command_rows = lambda: []
        self.sent = []
        self.warnings = []

    def unpin(self):
        pass

    def warn(self, note):
        self.warnings.append(note)

    def on_user_message(self, text, files=()):
        self.sent.append(text)


class BubbleVoice(unittest.TestCase):
    def setUp(self):
        try:
            from PySide6.QtWidgets import QApplication

            from botwidget.qt_ui.bubble_window import BubbleWindow
        except ImportError as error:
            raise unittest.SkipTest(f"no Qt: {error}") from error
        self.app = QApplication.instance() or QApplication([])
        self.face = FakeFace()
        self.bubble = BubbleWindow(self.face)
        self.addCleanup(self.bubble.close)

    def _wait_idle(self):
        for _ in range(200):
            self.app.processEvents()
            if not self.bubble._transcribing:
                return
            time.sleep(0.01)
        self.fail("transcription did not finish")

    def test_a_recorded_wav_becomes_the_text_sent_to_the_bot(self):
        """Should record on press, transcribe on release, and send the transcript."""
        recorder = mock.Mock()
        with mock.patch.object(speech, "Recorder", return_value=recorder), \
             mock.patch.object(speech, "transcribe_wav", return_value="Hallo bot") as transcribe:
            self.bubble._entry.mic_button.pressed.emit()
            self.assertTrue(recorder.start.called)
            self.bubble._entry.mic_button.released.emit()
            self._wait_idle()
        self.assertEqual(self.face.sent, ["Hallo bot"])
        self.assertEqual(self.bubble._entry.text(), "")
        transcribe.assert_called_once()

    def test_a_failed_transcription_shows_an_error_and_sends_nothing(self):
        """Should warn, keep the typed draft, and send nothing when transcription fails."""
        self.bubble._entry.setText("keep me")
        recorder = mock.Mock()
        with mock.patch.object(speech, "Recorder", return_value=recorder), \
             mock.patch.object(speech, "transcribe_wav",
                               side_effect=speech.SpeechError("whisper-cli not found")):
            self.bubble._entry.mic_button.pressed.emit()
            self.bubble._entry.mic_button.released.emit()
            self._wait_idle()
        self.assertEqual(self.face.sent, [])
        self.assertEqual(self.bubble._entry.text(), "keep me")
        self.assertIn("whisper-cli not found", self.face.warnings)

    def test_a_missing_recorder_warns_and_sends_nothing(self):
        """Should warn when no recorder exists and not start a transcription."""
        bad = mock.Mock()
        bad.start.side_effect = speech.SpeechError("No microphone recorder found: install pw-record or arecord.")
        with mock.patch.object(speech, "Recorder", return_value=bad):
            self.bubble._entry.mic_button.pressed.emit()
            self.bubble._entry.mic_button.released.emit()
        self.assertEqual(self.face.sent, [])
        self.assertTrue(any("No microphone recorder" in note for note in self.face.warnings))

    def test_typed_input_is_unchanged(self):
        """Should send exactly what was typed, through the same _send path."""
        self.bubble._entry.setText("typed input")
        self.bubble._send()
        self.assertEqual(self.face.sent, ["typed input"])
