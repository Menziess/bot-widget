"""Push-to-talk speech input: record with a system recorder, transcribe with whisper.cpp.

No QtMultimedia and no new dependency: the recorder is ``pw-record`` or ``arecord`` (both
present on the PC) and the transcriber is an optional ``whisper-cli`` binary the user installs.
The local model server is not changed; its ``/props`` modalities only tell whether it would
accept audio directly, and the widget sends text either way. Spoken answers are not part of this.
"""

import os
import re
import shutil
import signal
import subprocess

SAMPLE_RATE = 16000
_NOISE = ("whisper_", "ggml_", "load_", "main:", "system_info:", "init:", "backend_", "audio_")
_TIMESTAMP = re.compile(r"^\[[^\]]*-->\s*[^\]]*\]\s*")


class SpeechError(Exception):
    """No recorder, no transcriber, or a transcription that produced nothing."""


def accepts_audio(props) -> bool | None:
    """Whether a /props payload says the model takes audio input. None when it does not say."""
    if not isinstance(props, dict):
        return None
    modalities = props.get("modalities")
    if not isinstance(modalities, dict):
        return None
    value = modalities.get("audio")
    return value if isinstance(value, bool) else None


def word_error_rate(reference: str, hypothesis: str) -> float:
    """Word errors per reference word (Levenshtein over words). 0.0 for two empties, 1.0 for one."""
    ref = reference.split()
    hyp = hypothesis.split()
    if not ref:
        return 0.0 if not hyp else 1.0
    # Distance over words, keeping only the previous row.
    previous = list(range(len(hyp) + 1))
    for i, word in enumerate(ref, 1):
        current = [i]
        for j, other in enumerate(hyp, 1):
            current.append(min(previous[j] + 1, current[-1] + 1, previous[j - 1] + (word != other)))
        previous = current
    return previous[-1] / len(ref)


def mean_word_error(pairs) -> float:
    """Mean word error over (reference, hypothesis) pairs, for measuring a model on a few sentences."""
    pairs = list(pairs)
    if not pairs:
        return 0.0
    return sum(word_error_rate(ref, hyp) for ref, hyp in pairs) / len(pairs)


def parse_whisper_output(text: str) -> str:
    """The transcript from whisper-cli stdout: timestamped lines kept, init logs dropped."""
    lines = []
    for line in (text or "").splitlines():
        line = _TIMESTAMP.sub("", line).strip()
        if line and not line.startswith(_NOISE):
            lines.append(line)
    return " ".join(lines).strip()


def _setting(key: str, env_name: str, env=None) -> str:
    """Environment first, then widget.json; empty when neither says."""
    value = (env or os.environ).get(env_name, "")
    if isinstance(value, str) and value.strip():
        return value.strip()
    try:
        from botwidget.config import widget_config
        configured = widget_config().get(key)
    except Exception:
        configured = ""
    return configured.strip() if isinstance(configured, str) else ""


def find_recorder(env=None, which=shutil.which) -> str | None:
    """pw-record (PipeWire) before arecord (ALSA). None when neither is installed."""
    for name in ("pw-record", "arecord"):
        path = which(name)
        if path:
            return path
    return None


def recorder_argv(executable: str, path: str) -> list[str]:
    """One mono 16 kHz s16 WAV, the shape whisper.cpp reads. Stopping the process ends the file."""
    if os.path.basename(executable) == "pw-record":
        return [executable, "--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "s16", path]
    return [executable, "-t", "wav", "-r", str(SAMPLE_RATE), "-c", "1", "-f", "S16_LE", path]


class Recorder:
    """One push-to-talk recording: start on press, stop on release."""

    def __init__(self, executable: str | None = None, popen=subprocess.Popen):
        self.executable = executable or find_recorder()
        self._popen = popen
        self.proc = None

    @property
    def active(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def start(self, path: str) -> None:
        if not self.executable:
            raise SpeechError("No microphone recorder found: install pw-record or arecord.")
        if self.active:
            raise SpeechError("Already recording.")
        try:
            self.proc = self._popen(recorder_argv(self.executable, path), stdout=subprocess.DEVNULL,
                                   stderr=subprocess.DEVNULL, **({"start_new_session": True}
                                                                 if os.name != "nt" else {}))
        except OSError as error:
            raise SpeechError(f"Could not start the microphone recorder: {error}") from error

    def stop(self) -> None:
        """Ask the recorder to finish gracefully (SIGINT), then stop its whole group if it lingers."""
        proc, self.proc = self.proc, None
        if proc is None or proc.poll() is not None:
            return
        try:
            if os.name == "nt":
                proc.terminate()
            else:
                os.killpg(proc.pid, signal.SIGINT)
        except OSError:
            pass
        try:
            proc.wait(timeout=2.0)
            return
        except subprocess.TimeoutExpired:
            pass
        from harness.agent.procs import stop as stop_group
        stop_group(proc, grace=1.0)


def find_whisper_cli(env=None, which=shutil.which) -> str | None:
    """The whisper.cpp CLI: WHISPER_CLI, widget.json whisper_cli, then whisper-cli / whisper-cpp on PATH."""
    configured = _setting("whisper_cli", "WHISPER_CLI", env)
    if configured:
        return configured
    for name in ("whisper-cli", "whisper-cpp"):
        path = which(name)
        if path:
            return path
    return None


def whisper_model_path(env=None) -> str:
    """WHISPER_MODEL, widget.json whisper_model, else the conventional ggml-base.bin under the data home."""
    configured = _setting("whisper_model", "WHISPER_MODEL", env)
    if configured:
        return os.path.expanduser(configured)
    from botwidget.system.current import data_home
    return os.path.join(data_home(), "botwidget", "whisper", "ggml-base.bin")


def whisper_language(env=None) -> str:
    """The language code to ask for (nl, en, ...); empty means let whisper detect it."""
    return _setting("whisper_language", "WHISPER_LANGUAGE", env)


def transcribe_wav(path: str, *, executable: str | None = None, model: str | None = None,
                   language: str | None = None, runner=None, timeout: float = 120) -> str:
    """Transcribe one WAV with whisper-cli and return its text. Raises SpeechError on any failure."""
    executable = executable or find_whisper_cli()
    if not executable:
        raise SpeechError("whisper-cli not found: install whisper.cpp and put its model where "
                          "WHISPER_MODEL points, or set whisper_cli in widget.json.")
    model = model or whisper_model_path()
    if not os.path.isfile(model):
        raise SpeechError(f"Speech model not found at {model}: set WHISPER_MODEL to a ggml-*.bin file.")
    if language is None:
        language = whisper_language()
    argv = [executable, "-m", model, "-f", path]
    if language and language.lower() != "auto":
        argv += ["-l", language]
    run = runner or (lambda argv, timeout: subprocess.run(argv, capture_output=True, text=True, timeout=timeout))
    try:
        result = run(argv, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise SpeechError("Transcription timed out.") from error
    except OSError as error:
        raise SpeechError(f"Could not run the transcriber: {error}") from error
    if getattr(result, "returncode", 0) != 0:
        detail = (getattr(result, "stderr", "") or "").strip().splitlines()
        raise SpeechError(f"Transcription failed (exit {result.returncode}): "
                          f"{detail[0][:200] if detail else 'no detail'}")
    text = parse_whisper_output(getattr(result, "stdout", "") or "")
    if not text:
        raise SpeechError("Nothing heard in the recording.")
    return text
