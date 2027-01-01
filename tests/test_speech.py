"""Push-to-talk: a recorded WAV becomes text sent to the bot, a failed transcription sends
nothing, and typed input is unchanged. The transcriber and recorder are faked; no microphone
or speech model is needed."""

import os
import subprocess
import tempfile
import threading
import time
import unittest
import wave
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from botwidget import config, speech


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

    def test_transcribe_env_finds_the_local_library_and_missing_tests_the_cli(self):
        """Should add LD_LIBRARY_PATH for a local install, and say so when the binary cannot start."""
        with tempfile.TemporaryDirectory() as folder:
            lib = os.path.join(folder, "opt", "whisper", "lib")
            os.makedirs(lib)
            open(os.path.join(lib, "libwhisper.so.1"), "wb").close()
            env = speech.transcribe_env(os.path.join(folder, "bin", "whisper-cli"))
            self.assertIn(lib, env["LD_LIBRARY_PATH"].split(os.pathsep))
        speech._whisper_ok.clear()
        with mock.patch.object(speech.subprocess, "run", return_value=SimpleNamespace(returncode=127)):
            self.assertFalse(speech.whisper_cli_runs("/usr/bin/whisper-cli"))
        with mock.patch.object(speech, "find_whisper_cli", return_value="/usr/bin/whisper-cli"), \
             mock.patch.object(speech, "find_recorder", return_value="/usr/bin/pw-record"), \
             mock.patch.object(speech, "whisper_model_path", return_value="/tmp/model.bin"):
            self.assertIn("whisper.cpp (its libraries do not load)", speech.missing())

    def test_setup_request_installs_only_what_is_missing(self):
        """Should name the missing brew packages and the chosen model, and detect the language by default."""
        with mock.patch.object(speech, "find_whisper_cli", return_value=None), \
             mock.patch.object(speech, "find_recorder", return_value="/usr/bin/rec"):
            text = speech.setup_request("small", which=lambda name: "/opt/brew")
        self.assertIn("`/opt/brew install whisper-cpp`", text)
        self.assertIn("ggml-small.bin", text)
        with mock.patch.dict(os.environ, {"WHISPER_LANGUAGE": ""}), \
             mock.patch("botwidget.config.widget_config", return_value={}):
            self.assertEqual(speech.whisper_language(), "auto")

    def test_transcribe_without_a_cli_or_model_says_so(self):
        """Should name the missing piece instead of sending anything."""
        with mock.patch.object(speech, "find_whisper_cli", return_value=None):
            with self.assertRaisesRegex(speech.SpeechError, "whisper-cli not found"):
                speech.transcribe_wav("/tmp/x.wav", model="/tmp/model.bin")
        with self.assertRaisesRegex(speech.SpeechError, "Speech model not found"):
            speech.transcribe_wav("/tmp/x.wav", executable="/usr/bin/whisper-cli", model="/tmp/no-such-model.bin")

    def test_an_empty_or_silent_recording_says_why(self):
        """Should name a too short press and a muted microphone instead of running the transcriber."""
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "a.wav")
            open(path, "wb").close()
            with self.assertRaisesRegex(speech.SpeechError, "hold the button"):
                speech.check_recording(path)
            for frames, error in ((b"", "hold the button"), (b"\x01\x00" * speech.SAMPLE_RATE, "only silence")):
                with wave.open(path, "wb") as audio:
                    audio.setparams((1, 2, speech.SAMPLE_RATE, 0, "NONE", ""))
                    audio.writeframes(frames)
                with self.assertRaisesRegex(speech.SpeechError, error):
                    speech.check_recording(path)
        # A half-second clip with real audio is still too short: refuse before transcribing.
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "short.wav")
            with wave.open(path, "wb") as audio:
                audio.setparams((1, 2, speech.SAMPLE_RATE, 0, "NONE", ""))
                audio.writeframes(b"\x40\x00" * int(speech.SAMPLE_RATE * 0.2))
            with self.assertRaisesRegex(speech.SpeechError, "too short"):
                speech.check_recording(path)
            with tempfile.NamedTemporaryFile(suffix=".bin") as model:
                with self.assertRaisesRegex(speech.SpeechError, "too short"):
                    speech.transcribe_wav(path, executable="/usr/bin/whisper-cli",
                                           model=model.name, runner=lambda *a, **k: (_ for _ in ()).throw(AssertionError("should not run")))

    def test_transcribe_failure_and_silence_send_nothing(self):
        """Should turn a bad exit, a timeout, and an empty transcript into a SpeechError."""
        with tempfile.NamedTemporaryFile(suffix=".bin") as model:
            def failing(argv, timeout):
                return SimpleNamespace(returncode=1, stderr="load_backend: loaded BLAS\nerror: bad model\n")
            with self.assertRaisesRegex(speech.SpeechError, "error: bad model"):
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


class WakeWordSetting(unittest.TestCase):
    def test_wake_word_is_off_until_saved_on(self):
        """Should default off, and persist through save_widget_config like the other toggles."""
        with tempfile.TemporaryDirectory() as folder:
            old = config.CONFIG_PATH
            self.addCleanup(setattr, config, "CONFIG_PATH", old)
            config.CONFIG_PATH = os.path.join(folder, "widget.json")
            config._config_read[:] = [None, {}]
            self.assertFalse(config.wake_word_enabled())
            config.save_widget_config(wake_word=True)
            config._config_read[:] = [None, {}]
            self.assertTrue(config.wake_word_enabled())
            config.save_widget_config(wake_word=False)
            config._config_read[:] = [None, {}]
            self.assertFalse(config.wake_word_enabled())


class WakeWord(unittest.TestCase):
    def test_wake_phrase_matches_exact_two_words_only(self):
        """Should match "Hey Bot" in any case/punctuation, and reject near words and fragments."""
        for text in ("Hey Bot", "hey bot", "Hey, Bot!", "Well, hey bot, what is up?"):
            self.assertTrue(speech.is_wake_phrase(text), text)
        for text in ("Hey Bob", "Hello Bot", "Hey", "Bot", "Hey Botany", "", "Hey there"):
            self.assertFalse(speech.is_wake_phrase(text), text)

    def test_energy_gate_skips_silent_windows(self):
        """Should skip transcription for silence and run it for a loud window."""
        with tempfile.TemporaryDirectory() as folder:
            for amplitude, expected in ((1, False), (1000, True)):
                path = os.path.join(folder, f"{amplitude}.wav")
                with wave.open(path, "wb") as audio:
                    audio.setparams((1, 2, speech.SAMPLE_RATE, 0, "NONE", ""))
                    audio.writeframes(bytes([amplitude & 0xFF, (amplitude >> 8) & 0xFF]) * 100)
                self.assertEqual(speech.has_speech(path), expected)

    def _listener(self, transcripts, **kwargs):
        """A listener on a fake recorder that writes a loud WAV; transcripts are consumed in order."""
        class FakeRecorder:
            def start(self, path):
                with wave.open(path, "wb") as audio:
                    audio.setparams((1, 2, speech.SAMPLE_RATE, 0, "NONE", ""))
                    audio.writeframes(b"\xe8\x03" * 800)  # amplitude 1000

            def stop(self):
                pass

        remaining = list(transcripts)
        return speech.WakeListener(
            window_seconds=kwargs.pop("window_seconds", 0.05),
            utterance_seconds=kwargs.pop("utterance_seconds", 0.05),
            recorder_factory=FakeRecorder,
            transcribe=lambda _path: remaining.pop(0) if remaining else "nothing",
            ready=lambda: [], **kwargs)

    def test_no_send_without_a_wake_match(self):
        """Should never call on_wake or on_utterance for non-matching transcripts."""
        woken, heard = [], []
        listener = self._listener(["Hello Bob", "Hey there", "Hello Bot"],
                                 on_wake=lambda: woken.append(1),
                                 on_utterance=lambda text: heard.append(text))
        listener.start()
        time.sleep(0.3)
        listener.stop()
        self.assertEqual(woken, [])
        self.assertEqual(heard, [])

    def test_a_match_records_the_following_utterance_and_sends_it(self):
        """Should wake on the phrase and deliver only the following utterance as text."""
        heard = []
        done = threading.Event()
        listener = self._listener(
            ["Hello Bob", "Hey Bot", "Open the door"],
            on_wake=lambda: None,
            on_utterance=lambda text: (heard.append(text), done.set()))
        listener.start()
        self.assertTrue(done.wait(5))
        listener.stop()
        self.assertEqual(heard, ["Open the door"])

    def test_cancel_discards_the_utterance_and_resumes_listening(self):
        """Should drop the utterance recording on cancel, deliver nothing, and keep listening."""
        heard, woken = [], []
        woken_event = threading.Event()
        listener = self._listener(
            ["Hey Bot", "Open the door", "Hey Bot", "Close the door"],
            window_seconds=0.05, utterance_seconds=5.0,
            on_wake=lambda: (woken.append(1), woken_event.set()),
            on_utterance=lambda text: heard.append(text))
        listener.start()
        self.assertTrue(woken_event.wait(5))
        listener.cancel()
        time.sleep(0.3)
        listener.stop()
        self.assertEqual(heard, [])

    def _blocking_listener(self, heard, done_text):
        """A listener whose second transcription (the utterance) blocks until released."""
        class FakeRecorder:
            def start(self, path):
                with wave.open(path, "wb") as audio:
                    audio.setparams((1, 2, speech.SAMPLE_RATE, 0, "NONE", ""))
                    audio.writeframes(b"\xe8\x03" * 800)

            def stop(self):
                pass

        entered, release = threading.Event(), threading.Event()
        remaining = ["Hey Bot", "Hey Bot", done_text]
        calls = []
        def transcribe(_path):
            calls.append(1)
            if len(calls) == 2:
                entered.set()
                release.wait(5)
                return "Open the door"
            return remaining.pop(0) if remaining else "nothing"
        done = threading.Event()
        listener = speech.WakeListener(
            window_seconds=0.05, utterance_seconds=0.05, recorder_factory=FakeRecorder,
            transcribe=transcribe, ready=lambda: [],
            on_utterance=lambda text: (heard.append(text), done.set() if text == done_text else None))
        return listener, entered, release, done

    def test_cancel_during_utterance_transcription_drops_delivery(self):
        """Should drop an utterance cancelled while its transcription runs, then resume listening."""
        heard = []
        listener, entered, release, done = self._blocking_listener(heard, "Close the door")
        listener.start()
        self.assertTrue(entered.wait(5))
        listener.cancel()  # no recorder is active in this phase: only the flag can drop it
        release.set()
        self.assertTrue(done.wait(5))
        listener.stop()
        self.assertEqual(heard, ["Close the door"])

    def test_empty_utterance_drops_instead_of_leaving_the_heard_feedback_on(self):
        """Should drop on an empty utterance transcription, send nothing, and keep listening."""
        heard, dropped = [], []
        dropped_event = threading.Event()
        listener = self._listener(["Hey Bot", "   "],
                                   on_utterance=lambda text: heard.append(text),
                                   on_drop=lambda: (dropped.append(1), dropped_event.set()))
        listener.start()
        self.assertTrue(dropped_event.wait(5))
        time.sleep(0.2)
        listener.stop()
        self.assertEqual(heard, [])
        self.assertEqual(dropped, [1], "one wake, one drop; later silent windows must not drop again")

    def _loud_recorder(self, fail_on=()):
        """A recorder factory writing a loud WAV, failing start() on the given 1-based calls."""
        calls = []

        class FakeRecorder:
            def start(self, path):
                calls.append(1)
                if len(calls) in fail_on:
                    raise RuntimeError("no recorder")
                with wave.open(path, "wb") as audio:
                    audio.setparams((1, 2, speech.SAMPLE_RATE, 0, "NONE", ""))
                    audio.writeframes(b"\xe8\x03" * 800)

            def stop(self):
                pass

        return FakeRecorder

    def test_failed_utterance_transcription_drops_instead_of_sending(self):
        """Should drop when the utterance transcription raises, send nothing, and keep listening."""
        calls = []

        def transcribe(_path):
            calls.append(1)
            if len(calls) == 1:
                return "Hey Bot"
            if len(calls) == 2:
                raise RuntimeError("whisper failed")
            return "nothing"

        heard, dropped = [], []
        dropped_event = threading.Event()
        listener = speech.WakeListener(
            window_seconds=0.05, utterance_seconds=0.05, recorder_factory=self._loud_recorder(),
            transcribe=transcribe, ready=lambda: [],
            on_utterance=lambda text: heard.append(text),
            on_drop=lambda: (dropped.append(1), dropped_event.set()))
        listener.start()
        self.assertTrue(dropped_event.wait(5))
        time.sleep(0.2)
        listener.stop()
        self.assertEqual(heard, [])
        self.assertEqual(dropped, [1])

    def test_none_recorder_result_drops_and_resumes_listening(self):
        """Should drop when the utterance recorder fails, send nothing, and keep listening."""
        remaining = iter(["Hey Bot", "Open the door", "nothing"])
        heard, dropped = [], []
        dropped_event = threading.Event()
        listener = speech.WakeListener(
            window_seconds=0.05, utterance_seconds=0.05,
            recorder_factory=self._loud_recorder(fail_on={2}),  # the utterance, not the wake window
            transcribe=lambda _path: next(remaining, "nothing"), ready=lambda: [],
            on_utterance=lambda text: heard.append(text),
            on_drop=lambda: (dropped.append(1), dropped_event.set()))
        listener.start()
        self.assertTrue(dropped_event.wait(5))
        time.sleep(0.2)
        self.assertTrue(listener.active, "a failed utterance recorder must not kill the listener")
        listener.stop()
        self.assertEqual(heard, [])
        self.assertEqual(dropped, [1])

    def test_stop_during_transcription_keeps_thread_and_start_resumes_without_duplicate(self):
        """Should not clear the listener while a long transcription lives, and re-enabling should resume it."""
        heard = []
        listener, entered, release, done = self._blocking_listener(heard, "Close the door")
        listener.start()
        self.assertTrue(entered.wait(5))
        listener.stop(timeout=0.2)
        self.assertTrue(listener.active, "stop must not clear a still-running thread")
        self.assertIsNotNone(listener._thread)
        listener.start()  # re-enable while stopping: queue a resume, do not spawn a second listener
        release.set()
        self.assertTrue(done.wait(5))
        listener.stop()
        self.assertEqual(heard, ["Close the door"])


    def test_paused_listener_does_not_record_until_unpaused(self):
        """Should not open the recorder while paused, and record again once unpaused."""
        starts = []
        paused = [True]

        class FakeRecorder:
            def start(self, path):
                starts.append(path)
                with wave.open(path, "wb") as audio:
                    audio.setparams((1, 2, speech.SAMPLE_RATE, 0, "NONE", ""))
                    audio.writeframes(b"\xe8\x03" * 800)

            def stop(self):
                pass

        listener = speech.WakeListener(
            window_seconds=0.05, utterance_seconds=0.05, recorder_factory=FakeRecorder,
            transcribe=lambda _path: "nothing", ready=lambda: [], paused=lambda: paused[0])
        listener.start()
        time.sleep(0.3)
        self.assertEqual(starts, [])
        paused[0] = False
        deadline = time.monotonic() + 2
        while not starts and time.monotonic() < deadline:
            time.sleep(0.01)
        listener.stop()
        self.assertTrue(starts)

    def test_pause_mid_window_aborts_the_recording(self):
        """Should stop a window already recording when a mic hold starts, instead of holding the mic."""
        paused = [False]
        started = threading.Event()

        class FakeRecorder:
            def start(self, path):
                started.set()

            def stop(self):
                pass

        listener = speech.WakeListener(
            window_seconds=5.0, utterance_seconds=0.05, recorder_factory=FakeRecorder,
            transcribe=lambda _path: "nothing", ready=lambda: [], paused=lambda: paused[0])
        result = []
        thread = threading.Thread(target=lambda: result.append(listener._record(5.0)))
        thread.start()
        self.assertTrue(started.wait(2))
        paused[0] = True
        thread.join(2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(result, [None])


class FakeFace:
    def __init__(self):
        self.agent_id = "test"
        self.prompt_history = lambda: []
        self.command_rows = lambda: []
        self.sent = []
        self.shown = []
        self.warnings = []
        self.updates = 0

    def update(self):
        self.updates += 1

    def say_briefly(self, text, seconds, role="bot"):
        self.shown.append((role, text))

    def unpin(self):
        pass

    def warn(self, note):
        self.warnings.append(note)

    def clear_warn(self):
        self.warnings.clear()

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
        ready = mock.patch.object(speech, "missing", return_value=[])
        ready.start()
        self.addCleanup(ready.stop)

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
        self.assertEqual(self.face.shown, [("user", "Hallo bot")])
        self.assertEqual(self.bubble._entry.text(), "")
        self.assertTrue(self.bubble._entry.isReadOnly(), "held until a new bot message clears _voice_sent")
        self.assertTrue(self.bubble._voice_sent)
        transcribe.assert_called_once()

    def test_the_hotkey_toggles_recording(self):
        """Should start on one press, stop on the next, and transcribe once."""
        recorder = mock.Mock()
        with mock.patch.object(speech, "Recorder", return_value=recorder), \
             mock.patch.object(speech, "transcribe_wav", return_value="Hallo bot") as transcribe:
            self.bubble.toggle_voice()
            self.assertTrue(recorder.start.called)
            self.bubble.toggle_voice()
            self._wait_idle()
        self.assertEqual(self.face.sent, ["Hallo bot"])
        transcribe.assert_called_once()

    def test_the_input_disables_on_press_without_waiting_for_a_poll(self):
        """Should disable the field at mic press and re-enable it when a transcription fails."""
        recorder = mock.Mock()
        with mock.patch.object(speech, "Recorder", return_value=recorder), \
             mock.patch.object(speech, "transcribe_wav", side_effect=speech.SpeechError("boom")):
            self.bubble._entry.mic_button.pressed.emit()
            self.assertTrue(self.bubble._entry.isReadOnly(), "held as soon as recording starts")
            self.assertTrue(self.bubble._entry.mic_button.isEnabled(), "the mic stays pressable while the field is held")
            from PySide6.QtCore import Qt
            from PySide6.QtTest import QTest
            self.bubble._entry.setFocus()
            QTest.keyClick(self.bubble._entry, Qt.Key_A)
            self.assertEqual(self.bubble._entry.text(), "", "typing is blocked while recording")
            self.bubble._entry.mic_button.released.emit()
            self._wait_idle()
        self.assertFalse(self.bubble._entry.isReadOnly(), "a failed transcription frees the field again")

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

    def test_a_new_press_clears_the_previous_warning(self):
        """Should drop the last warning at once, so it is not read as a verdict on the new recording."""
        self.face.warn("Recording too short")
        recorder = mock.Mock()
        with mock.patch.object(speech, "Recorder", return_value=recorder):
            self.bubble._entry.mic_button.pressed.emit()
        self.assertEqual(self.face.warnings, [])
        self.assertTrue(recorder.start.called)

    def test_closing_the_bubble_drops_an_unfinished_recording(self):
        """Should stop the recorder and transcribe nothing when the bubble closes mid-hold."""
        recorder = mock.Mock()
        with mock.patch.object(speech, "Recorder", return_value=recorder), \
             mock.patch.object(speech, "transcribe_wav", return_value="Hallo bot") as transcribe:
            self.bubble._entry.mic_button.pressed.emit()
            self.bubble.close()
            for _ in range(10):  # past the release watcher's 40 ms interval
                self.app.processEvents()
                time.sleep(0.01)
        self.assertTrue(recorder.stop.called)
        self.assertIsNone(self.bubble._recording)
        self.assertFalse(self.bubble._voice_release_watcher.isActive())
        transcribe.assert_not_called()

    def test_dismissing_the_bubble_drops_an_unfinished_recording(self):
        """Should stop the recorder and transcribe nothing when close_bubble hides the bubble mid-hold."""
        recorder = mock.Mock()
        with mock.patch.object(speech, "Recorder", return_value=recorder), \
             mock.patch.object(speech, "transcribe_wav", return_value="Hallo bot") as transcribe:
            self.bubble._entry.mic_button.pressed.emit()
            self.bubble.kind = "say"  # close_bubble only acts on an open bubble
            self.assertTrue(self.bubble.close_bubble("unpin"))
            for _ in range(10):  # past the release watcher's 40 ms interval
                self.app.processEvents()
                time.sleep(0.01)
        self.assertTrue(recorder.stop.called)
        self.assertIsNone(self.bubble._recording)
        self.assertFalse(self.bubble.isVisible())
        self.assertFalse(self.bubble._voice_release_watcher.isActive())
        transcribe.assert_not_called()

    def test_a_press_with_something_missing_offers_setup_and_records_nothing(self):
        """Should ask to set voice input up instead of starting the recorder."""
        self.face.offer_voice_setup = mock.Mock()
        with mock.patch.object(speech, "missing", return_value=["a speech model"]), \
             mock.patch.object(speech, "Recorder") as recorder:
            self.bubble._entry.mic_button.pressed.emit()
        recorder.assert_not_called()
        self.face.offer_voice_setup.assert_called_once()

    def test_the_mic_is_only_there_for_an_empty_field(self):
        """Should go once something is typed and come back when the field is empty again."""
        mic = self.bubble._entry.mic_button
        self.bubble._entry.setText("a")
        for _ in range(100):
            if mic.isHidden():
                break
            time.sleep(0.01)
            self.app.processEvents()
        self.assertTrue(mic.isHidden())
        self.bubble._entry.setText("")
        self.assertFalse(mic.isHidden())

    def test_the_voice_hint_survives_a_poll_that_resets_the_placeholder(self):
        """Should keep 'Transcribing…' while transcribing, not mix it with 'Send a message…'."""
        self.bubble._transcribing = True
        self.bubble._voice_state("busy", "Transcribing…")
        self.bubble.set_queueing(False)
        self.assertEqual(self.bubble._entry.placeholderText(), "Transcribing…")
        self.bubble._transcribing = False
        self.bubble._voice_state("")
        self.bubble.set_queueing(False)
        self.assertEqual(self.bubble._entry.placeholderText(), "Send a message…")

    def test_the_loading_border_runs_while_transcribing(self):
        """Should animate the busy border during transcribing, and stop when the voice state clears."""
        self.bubble._transcribing = True
        self.bubble._voice_state("busy", "Transcribing…")
        self.assertTrue(self.bubble._busy.isActive())
        self.bubble._transcribing = False
        self.bubble._voice_state("")
        self.assertFalse(self.bubble._busy.isActive())

    def test_the_input_is_disabled_until_the_bot_answers_a_voice_message(self):
        """Should disable the field while transcribing and while the bot works after a voice send."""
        self.bubble._transcribing = True
        self.bubble.set_queueing(False)
        self.assertTrue(self.bubble._entry.isReadOnly())
        self.bubble._transcribing = False
        self.bubble._voice_sent = True
        self.bubble.set_queueing(False)  # the poll right after a send still sees no turn
        self.assertTrue(self.bubble._entry.isReadOnly(), "still held: the turn has not been seen yet")
        self.assertTrue(self.bubble._voice_sent)
        self.bubble.set_queueing(True)  # the turn runs
        self.assertTrue(self.bubble._entry.mic_button.isEnabled(), "the mic stays pressable while held")
        self.bubble.set_queueing(False)  # turn over (answered or interrupted): release
        self.assertFalse(self.bubble._entry.isReadOnly())
        self.assertFalse(self.bubble._voice_sent)

    def test_release_with_the_pointer_no_longer_over_the_mic_still_stops(self):
        """Should stop when the mouse goes up after the bubble moved the mic away, and not before."""
        from PySide6.QtCore import Qt
        recorder = mock.Mock()
        with mock.patch.object(speech, "Recorder", return_value=recorder), \
             mock.patch.object(speech, "transcribe_wav", return_value="hi"):
            self.bubble._entry.mic_button.pressed.emit()
            self.assertTrue(self.bubble._voice_release_watcher.isActive())
            self.assertIsNotNone(self.bubble._recording)
            with mock.patch("PySide6.QtWidgets.QApplication.mouseButtons", return_value=Qt.LeftButton):
                self.bubble._voice_mouse_released()  # still down: keep holding
            self.assertIsNotNone(self.bubble._recording)
            with mock.patch("PySide6.QtWidgets.QApplication.mouseButtons", return_value=Qt.NoButton):
                self.bubble._voice_mouse_released()
            self.assertIsNone(self.bubble._recording)
            self._wait_idle()
        self.assertEqual(self.face.sent, ["hi"])

    def test_a_stop_releases_the_field_after_a_voice_message(self):
        """Should reopen the field once the turn ends, even without a new bot message."""
        self.bubble._voice_sent = True
        self.bubble._voice_seen_working = True
        self.bubble._entry.setReadOnly(True)
        self.bubble.set_queueing(False)
        self.assertFalse(self.bubble._voice_sent)
        self.assertFalse(self.bubble._entry.isReadOnly())

    def test_a_dropped_wake_utterance_clears_the_heard_feedback_and_keeps_a_mic_hold(self):
        """Should clear _wake_capturing and restore Listening… when the mic is held, sending nothing."""
        from botwidget.qt_ui.faces import Faces
        self.bubble._wake_heard()
        self.bubble._recording = mock.Mock()  # a mic hold, so _wake_utterance must drop
        faces = Faces.__new__(Faces)
        faces.faces = {"test": SimpleNamespace(bubble=self.bubble)}
        faces._wake_utterance("Open the door")
        self.assertEqual(self.face.sent, [])
        self.assertFalse(self.bubble._wake_capturing)
        self.assertEqual(self.bubble._entry.placeholderText(), "Listening… release to send")
        self.bubble._recording = None

    def test_a_dropped_wake_capture_clears_the_heard_feedback(self):
        """Should clear _wake_capturing and restore normal mic behaviour when a wake ends undelivered."""
        from botwidget.qt_ui.faces import Faces
        self.bubble._wake_heard()
        self.assertTrue(self.bubble._wake_capturing)
        faces = Faces.__new__(Faces)
        faces.faces = {"test": SimpleNamespace(bubble=self.bubble)}
        faces._wake_dropped()
        self.assertFalse(self.bubble._wake_capturing)
        self.assertEqual(self.face.sent, [])
        self.assertEqual(self.bubble._entry.placeholderText(), "Send a message…")

    def _wake_faces(self, other=None):
        """A Faces holding this bubble's face first; the bubble is hidden, as in the normal closed-bubble wake."""
        from botwidget.qt_ui.faces import Faces
        faces = Faces.__new__(Faces)
        faces.faces = {"test": self.face, "other": other} if other is not None else {"test": self.face}
        self.face.faces = faces
        self.face.bubble = self.bubble
        return faces

    def test_a_closed_bubble_wake_remembers_the_face_and_shows_face_feedback(self):
        """Should wake the first face even with no bubble visible, and mark the face itself."""
        other_bubble = mock.Mock()
        other_bubble.isVisible.return_value = False
        other = SimpleNamespace(bubble=other_bubble, wake_listening=False)
        faces = self._wake_faces(other)
        self.assertFalse(self.bubble.isVisible())
        faces._wake_heard()
        self.assertIs(faces._wake_face, self.face)
        self.assertTrue(self.bubble._wake_capturing)
        self.assertTrue(self.face.wake_listening)
        other_bubble._wake_heard.assert_not_called()

    def test_escape_and_mic_cancel_reach_the_remembered_woken_face(self):
        """Should clear the remembered face and its feedback from Escape and from a mic press."""
        faces = self._wake_faces()
        faces._wake_heard()
        self.bubble._on_escape()
        self.assertFalse(self.bubble._wake_capturing)
        self.assertIsNone(faces._wake_face)
        self.assertFalse(self.face.wake_listening)
        faces._wake_heard()
        self.bubble._entry.mic_button.pressed.emit()
        self.assertFalse(self.bubble._wake_capturing)
        self.assertIsNone(faces._wake_face)

    def test_a_visibility_change_mid_capture_drops_the_woken_face_not_the_new_one(self):
        """Should drop the remembered face when it is busy, even if another bubble became visible."""
        other_bubble = mock.Mock()
        other_bubble.isVisible.return_value = False
        other = SimpleNamespace(bubble=other_bubble)
        faces = self._wake_faces(other)
        faces._wake_heard()
        other_bubble.isVisible.return_value = True  # visibility changes mid-capture
        self.bubble._recording = mock.Mock()  # the woken face is busy holding the mic
        faces._wake_utterance("Open the door")
        self.assertEqual(self.face.sent, [])
        self.assertFalse(self.bubble._wake_capturing)
        self.assertIsNone(faces._wake_face)
        self.assertEqual(self.bubble._entry.placeholderText(), "Listening… release to send")
        other_bubble._wake_drop.assert_not_called()
        self.bubble._recording = None

    def test_delivery_goes_to_the_remembered_face_not_the_now_visible_one(self):
        """Should deliver to the woken face even when another bubble became visible mid-capture."""
        other_bubble = mock.Mock()
        other_bubble.isVisible.return_value = False
        other = SimpleNamespace(bubble=other_bubble)
        faces = self._wake_faces(other)
        faces._wake_heard()
        other_bubble.isVisible.return_value = True  # visibility changes mid-capture
        faces._wake_utterance("Open the door")
        self.assertEqual(self.face.sent, ["Open the door"])
        self.assertFalse(self.bubble._wake_capturing)
        self.assertIsNone(faces._wake_face)
        other_bubble._wake_deliver.assert_not_called()

    def test_closed_bubble_wake_repaints_the_face_dot(self):
        """Should request a repaint when wake feedback is set and cleared, so the dot shows with no bubble."""
        faces = self._wake_faces()
        before = self.face.updates
        faces._wake_heard()
        self.assertTrue(self.face.wake_listening)
        self.assertGreater(self.face.updates, before)
        faces._wake_dropped()
        self.assertFalse(self.face.wake_listening)
        self.assertGreater(self.face.updates, before + 1)

    def test_mic_busy_reports_a_hold_or_transcription(self):
        """Should report the mic busy while a hold or transcription runs, and free when both end."""
        faces = self._wake_faces()
        self.assertFalse(faces._mic_busy())
        self.bubble._recording = mock.Mock()
        self.assertTrue(faces._mic_busy())
        self.bubble._recording = None
        self.bubble._transcribing = True
        self.assertTrue(faces._mic_busy())
        self.bubble._transcribing = False
        self.assertFalse(faces._mic_busy())

    def test_typed_input_is_unchanged(self):
        """Should send exactly what was typed, through the same _send path."""
        self.bubble._entry.setText("typed input")
        self.bubble._send()
        self.assertEqual(self.face.sent, ["typed input"])
