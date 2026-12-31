"""Push-to-talk speech input: record with a system recorder, transcribe with whisper.cpp.

No QtMultimedia and no new dependency: the recorder is ``pw-record``, ``arecord`` or SoX ``rec`` and the
transcriber is ``whisper-cli``. When one is missing the widget offers to have the bot install it.
The local model server is not changed; its ``/props`` modalities only tell whether it would
accept audio directly, and the widget sends text either way. Spoken answers are not part of this.
"""

import os
import re
import shutil
import signal
import subprocess
import sys
import wave
from array import array

SAMPLE_RATE = 16000
_NOISE = ("whisper_", "ggml_", "load_", "main:", "system_info:", "init:", "backend_", "audio_")
_TIMESTAMP = re.compile(r"^\[[^\]]*-->\s*[^\]]*\]\s*")


# A login item starts with a bare PATH, so package manager folders are looked in too.
_EXTRA_PATH = ("/opt/homebrew/bin", "/usr/local/bin", "/home/linuxbrew/.linuxbrew/bin")
MODELS = {"base": "ggml-base.bin", "small": "ggml-small.bin"}
_MODEL_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/"


def _which(name: str) -> str | None:
    return shutil.which(name) or shutil.which(name, path=os.pathsep.join(_EXTRA_PATH))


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
        line = _TIMESTAMP.sub("", line).replace("[BLANK_AUDIO]", "").strip()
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


def find_recorder(env=None, which=_which) -> str | None:
    """pw-record (PipeWire), arecord (ALSA) or rec (SoX, works on macOS). None when none is installed."""
    for name in ("pw-record", "arecord", "rec"):
        path = which(name)
        if path:
            return path
    return None


def recorder_argv(executable: str, path: str) -> list[str]:
    """One mono 16 kHz s16 WAV, the shape whisper.cpp reads. Stopping the process ends the file."""
    name = os.path.basename(executable)
    if name == "pw-record":
        return [executable, "--rate", str(SAMPLE_RATE), "--channels", "1", "--format", "s16", path]
    if name == "rec":
        return [executable, "-t", "wav", "-r", str(SAMPLE_RATE), "-c", "1", "-b", "16", path]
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
            raise SpeechError("No microphone recorder found: install pw-record, arecord or SoX.")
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


def find_whisper_cli(env=None, which=_which) -> str | None:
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
    """WHISPER_MODEL, widget.json whisper_model, else the best model under the data home, else where base goes."""
    configured = _setting("whisper_model", "WHISPER_MODEL", env)
    if configured:
        return os.path.expanduser(configured)
    from botwidget.system.current import data_home
    folder = os.path.join(data_home(), "botwidget", "whisper")
    small = os.path.join(folder, MODELS["small"])
    return small if os.path.isfile(small) else os.path.join(folder, MODELS["base"])


def _lib_dirs(executable: str) -> list[str]:
    """Directories that hold libwhisper.so.1 for a whisper-cli installed next to them.

    A local (non-package-manager) install puts the binaries in one folder and the libraries
    in a sibling ``opt/whisper/lib``; a package install puts them in the system library path.
    Only directories that actually contain the library are returned."""
    home = os.path.expanduser("~/.local/opt/whisper/lib")
    candidates = [home, os.path.join(os.path.dirname(os.path.abspath(executable)), "..", "opt", "whisper", "lib"),
                   "/usr/lib/x86_64-linux-gnu", "/usr/lib"]
    found = []
    for folder in candidates:
        folder = os.path.normpath(folder)
        if folder not in found and os.path.isfile(os.path.join(folder, "libwhisper.so.1")):
            found.append(folder)
    return found


def transcribe_env(executable: str) -> dict:
    """os.environ plus the library path whisper-cli needs, so a local install starts without
    LD_LIBRARY_PATH having been exported (a login shell export does not reach the widget)."""
    env = dict(os.environ)
    dirs = _lib_dirs(executable)
    if dirs:
        env["LD_LIBRARY_PATH"] = os.pathsep.join(dirs + ([env["LD_LIBRARY_PATH"]] if env.get("LD_LIBRARY_PATH") else []))
        backend = os.path.join(dirs[0], "ggml", "backends0", "libggml-cpu-x64.so")
        if os.path.isfile(backend) and "GGML_BACKEND_PATH" not in env:
            env["GGML_BACKEND_PATH"] = backend
    return env


_whisper_ok: dict = {}


def whisper_cli_runs(executable: str) -> bool:
    """Whether whisper-cli actually starts (its libraries load), cached per executable path."""
    if executable in _whisper_ok:
        return _whisper_ok[executable]
    try:
        ok = subprocess.run([executable, "-h"], capture_output=True, timeout=5,
                            env=transcribe_env(executable)).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    _whisper_ok[executable] = ok
    return ok


def missing() -> list[str]:
    """What voice input still needs, in words for the user; empty when it is ready."""
    needs = []
    if not find_recorder():
        needs.append("a microphone recorder")
    cli = find_whisper_cli()
    if not cli:
        needs.append("whisper.cpp (speech to text)")
    elif not whisper_cli_runs(cli):
        needs.append("whisper.cpp (its libraries do not load)")
    if not os.path.isfile(whisper_model_path()):
        needs.append("a speech model")
    return needs


def setup_request(size: str, which=_which) -> str:
    """The message that asks the bot to install what is missing, with a model of this size."""
    steps = []
    packages = ([] if find_whisper_cli() else ["whisper-cpp"]) + ([] if find_recorder() else ["sox"])
    brew = which("brew")
    if packages and brew:
        steps.append(f"run `{brew} install {' '.join(packages)}`")
    elif packages:
        steps.append("install whisper.cpp (the `whisper-cli` command) and a recorder (pw-record, arecord or SoX) "
                     "with this computer's package manager")
    path = os.path.join(os.path.dirname(whisper_model_path()), MODELS[size])
    if not os.path.isfile(path):
        steps.append(f'run `mkdir -p "{os.path.dirname(path)}" && curl -L --fail -o "{path}.part" '
                     f'{_MODEL_URL}{MODELS[size]} && mv "{path}.part" "{path}"`')
    return "Set up voice input for me: " + ", then ".join(steps) + ". Tell me when I can use the microphone."


def whisper_language(env=None) -> str:
    """The language code to ask for (nl, en, ...); auto lets whisper detect it, its own default is English."""
    return _setting("whisper_language", "WHISPER_LANGUAGE", env) or "auto"


# Below this duration a press is a click, not speech: whisper pads the clip and
# returns junk or nothing, so refuse before paying for a transcription.
MIN_RECORD_SECONDS = 0.5


def check_recording(path: str, *, min_seconds: float = MIN_RECORD_SECONDS) -> None:
    """Say what is wrong with a recording the transcriber could only fail on or make nothing of."""
    try:
        with wave.open(path, "rb") as audio:
            frames = audio.getnframes()
            samples = array("h", audio.readframes(frames))
            rate = audio.getframerate()
    except FileNotFoundError:
        return  # the transcriber names it
    except (wave.Error, EOFError, ValueError):
        samples = array("h")
        rate = SAMPLE_RATE
    if not samples:
        raise SpeechError("Nothing was recorded: hold the button while you speak.")
    if rate and frames / rate < min_seconds:
        raise SpeechError(f"Recording too short: hold the button for at least {min_seconds:g} seconds while you speak.")
    # A microphone that is off or not allowed gives zeros; a quiet room already gives more than this.
    if max(map(abs, samples)) <= 2:
        where = (" Allow Bot Widget under System Settings > Privacy & Security > Microphone."
                 if sys.platform == "darwin" else "")
        raise SpeechError("The microphone gave only silence." + where)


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
    check_recording(path)
    if language is None:
        language = whisper_language()
    argv = [executable, "-m", model, "-f", path]
    argv += ["-l", language or "auto"]
    env = transcribe_env(executable)
    run = runner or (lambda argv, timeout: subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=env))
    try:
        result = run(argv, timeout=timeout)
    except subprocess.TimeoutExpired as error:
        raise SpeechError("Transcription timed out.") from error
    except OSError as error:
        raise SpeechError(f"Could not run the transcriber: {error}") from error
    if getattr(result, "returncode", 0) != 0:
        # whisper-cli prints what it loads first, so the reason is in an error line or at the end.
        lines = (getattr(result, "stderr", "") or "").strip().splitlines()
        detail = next((line for line in lines if line.startswith("error:")), lines[-1] if lines else "no detail")
        raise SpeechError(f"Transcription failed (exit {result.returncode}): {detail[:200]}")
    text = parse_whisper_output(getattr(result, "stdout", "") or "")
    if not text:
        raise SpeechError("Nothing heard in the recording.")
    return text
