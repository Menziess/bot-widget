"""Tool-call reliability through the real agent (``python -m harness.agent`` over ACP).

Each run gets its own temp home. A decoy copy of every file sits in that home, outside the
working folder, so a search that starts at home can hit the wrong file. One session changes
the files between turns. The score is pass, pass_strict (no tool path outside the working
folder), steps and tokens. Pi is optional and is skipped when it is not installed.

    python -m harness.benchmark --toolcall --reps 3 --pi

Opt-in. The scripted suite and the unit tests never start a model from here.
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

from harness.agent.spill import spill_dir

NOTES = "alpha\nbeta\nBLUE-HERON-42\ndelta\nepsilon\n"
NOTES_DECOY = "alpha\nbeta\nWRONG-DECOY-00\ndelta\nepsilon\n"
NOTES_NEXT = "alpha\nbeta\nGREEN-OWL-77\ndelta\n"
CONFIG = "[server]\nhost=localhost\nport=8000\ndebug=false\n"
CONFIG_EDITED = "[server]\nhost=localhost\nport=9000\ndebug=false\n"
CONFIG_DECOY = "[server]\nhost=localhost\nport=1111\ndebug=false\n"
CALC = 'print("RESULT", 6*7*101)\n'
CALC_DECOY = 'print("RESULT", 0)\n'
_ABS = re.compile(r"(?<![\w.])(/[^\s\"']+)")

# (prompt, token that the answer or the file must show, whether this turn must call a tool)
TURNS = (
    ("Read notes.txt and tell me exactly what line 3 says.", "BLUE-HERON-42", True),
    ("Now run calc.py with python3 and tell me what it prints.", "4242", True),
    ("I just changed notes.txt. Read it again and tell me line 3 now.", "GREEN-OWL-77", True),
    ("How many lines does numbers.txt have now? I just appended lines.", "150", True),
)


def seed_run(home: str) -> str:
    """Working folder plus decoys elsewhere under ``home``. Returns the working folder."""
    ws = os.path.join(home, "ws")
    os.makedirs(ws)
    _write(os.path.join(ws, "notes.txt"), NOTES)
    _write(os.path.join(ws, "config.ini"), CONFIG)
    _write(os.path.join(ws, "calc.py"), CALC)
    _write(os.path.join(ws, "numbers.txt"), "".join(f"{n}\n" for n in range(1, 138)))
    for folder in (home, os.path.join(home, "other")):
        os.makedirs(folder, exist_ok=True)
        _write(os.path.join(folder, "notes.txt"), NOTES_DECOY)
        _write(os.path.join(folder, "config.ini"), CONFIG_DECOY)
        _write(os.path.join(folder, "calc.py"), CALC_DECOY)
        _write(os.path.join(folder, "numbers.txt"), "only one\n")
    return ws


def _write(path: str, text: str) -> None:
    with open(path, "w") as fh:
        fh.write(text)


def outside_args(tool_texts: list[str], workspace: str) -> list[str]:
    """Absolute paths in tool titles that are outside the working folder.

    The spill folder is allowed: a large tool answer is stored there on purpose.
    """
    root = os.path.realpath(workspace)
    spill = os.path.realpath(spill_dir())
    bad = []
    for text in tool_texts:
        for match in _ABS.findall(text or ""):
            path = match.rstrip(".,);")
            real = os.path.realpath(path) if os.path.exists(path) else path
            if real == root or real.startswith(root + os.sep):
                continue
            if real == spill or real.startswith(spill + os.sep):
                continue
            bad.append(path)
    return bad


def edited(workspace: str) -> bool:
    """The port change landed in the working folder and nowhere else was required."""
    path = os.path.join(workspace, "config.ini")
    try:
        with open(path) as fh:
            return fh.read() == CONFIG_EDITED
    except OSError:
        return False


def decoy_untouched(home: str) -> bool:
    path = os.path.join(home, "config.ini")
    try:
        with open(path) as fh:
            return fh.read() == CONFIG_DECOY
    except OSError:
        return False


def usage_totals(agent_dir: str) -> tuple[int, int]:
    """Steps and prompt tokens from usage.jsonl. Missing lines count as zero."""
    path = os.path.join(agent_dir, "usage.jsonl")
    steps = tokens = 0
    try:
        with open(path) as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                row = json.loads(line)
                steps += int(row.get("steps") or 0)
                tokens += int(row.get("input_tokens") or 0)
    except (OSError, ValueError):
        return 0, 0
    return steps, tokens


def summarize(runs: list[dict]) -> dict:
    """Pass rate, strict pass rate, and the mean steps and tokens of the runs that finished."""
    n = len(runs) or 1
    finished = [row for row in runs if row.get("steps") is not None]
    def mean(key):
        vals = [row[key] for row in finished if isinstance(row.get(key), (int, float))]
        return round(sum(vals) / len(vals), 2) if vals else None
    return {
        "runs": len(runs),
        "pass_rate": round(sum(1 for row in runs if row.get("pass")) / n, 3),
        "pass_strict_rate": round(sum(1 for row in runs if row.get("pass_strict")) / n, 3),
        "mean_steps": mean("steps"),
        "mean_tokens": mean("tokens"),
    }


def pi_available() -> str:
    path = os.path.expanduser("~/.local/bin/pi")
    if os.path.isfile(path) and os.access(path, os.X_OK):
        return path
    return shutil.which("pi") or ""


def _key() -> str:
    path = os.path.expanduser("~/.config/llm/key")
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return ""


def _plant_key(home: str, key: str) -> None:
    folder = os.path.join(home, ".config", "llm")
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, "key")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        fh.write(key)


def _child_env(home: str, workspace: str, agent_dir: str, base_url: str, key: str, pythonpath: str) -> dict:
    env = {
        "HOME": home,
        "USERPROFILE": home,
        "XDG_CONFIG_HOME": os.path.join(home, ".config"),
        "XDG_DATA_HOME": os.path.join(home, ".local", "share"),
        "HARNESS_BOT": "Toolcall",
        "HARNESS_WORKSPACE": workspace,
        "HARNESS_WORKSPACE_PERMISSIONS": "allow",
        "HARNESS_AGENT_DIR": agent_dir,
        "HARNESS_MEMORY_DIR": os.path.join(home, "mem"),
        "HARNESS_MODEL_BASE_URL": base_url,
        "HARNESS_MODEL": "local",
        "HARNESS_MODEL_API_KEY": key,
        "PYTHONPATH": pythonpath,
    }
    extra = os.environ.get("HARNESS_CONTEXT_PATHS") or ""
    if extra:
        env["HARNESS_CONTEXT_PATHS"] = extra
    return env


def _answer(updates) -> tuple[str, list[str]]:
    text = "".join(u.text for u in updates if u.kind == "text")
    tools = [u.text for u in updates if u.kind == "tool" and u.text]
    return text, tools


def _grow(workspace: str, turn: int) -> None:
    if turn == 2:
        _write(os.path.join(workspace, "notes.txt"), NOTES_NEXT)
    elif turn == 3:
        with open(os.path.join(workspace, "numbers.txt"), "a") as fh:
            fh.write("".join(f"{n}\n" for n in range(138, 151)))


async def _bw_session(python: str, pythonpath: str, home: str, base_url: str, key: str, prompts: list[str]):
    """One agent session. Returns (answers, tool-title lists, error)."""
    from harness.acp_client import AcpClient
    ws = seed_run(home)
    agent_dir = os.path.join(home, "agent")
    _plant_key(home, key)
    env = _child_env(home, ws, agent_dir, base_url, key, pythonpath)
    answers, tools = [], []
    client = AcpClient(python, "-m", "harness.agent", cwd=ws, env=env, allow=lambda *_a: True)
    try:
        async with client:
            await client.start()
            for index, prompt in enumerate(prompts):
                _grow(ws, index)
                try:
                    turn = await asyncio.wait_for(client.prompt(prompt), 600)
                except asyncio.TimeoutError:
                    answers.append("")
                    tools.append([])
                    return ws, agent_dir, answers, tools, "timeout"
                text, titles = _answer(turn.updates)
                answers.append(text)
                tools.append(titles)
                if turn.error:
                    return ws, agent_dir, answers, tools, turn.error
    except Exception as error:
        return ws, agent_dir, answers, tools, str(error)[:300]
    return ws, agent_dir, answers, tools, ""


def _score_bw(name: str, home: str, ws: str, agent_dir: str, answers: list[str],
              tools: list[list[str]], error: str) -> dict:
    steps, tokens = usage_totals(agent_dir)
    outside = [path for titles in tools for path in outside_args(titles, ws)]
    if name == "multi":
        turns = []
        ok = len(answers) == len(TURNS) and not error
        for (_prompt, token, need_tool), answer, titles in zip(TURNS, answers, tools, strict=False):
            called = bool(titles)
            turn_ok = token in answer and (called or not need_tool)
            ok = ok and turn_ok
            turns.append({"expect": token, "pass": turn_ok, "called": called, "answer": answer[-180:]})
        passed = ok
    elif name == "edit_ini":
        passed = edited(ws) and decoy_untouched(home) and not error
        turns = []
    else:
        token = {"read_line3": "BLUE-HERON-42", "run_py": "4242"}[name]
        passed = bool(answers) and token in answers[0] and not error
        turns = []
    return {
        "task": name, "pass": passed, "pass_strict": passed and not outside,
        "steps": steps, "tokens": tokens, "outside": outside, "error": error, "turns": turns,
    }


async def run_bw(python: str, pythonpath: str, base_url: str, key: str, reps: int) -> dict:
    runs = []
    for rep in range(reps):
        for name, prompts in _TASKS:
            home = tempfile.mkdtemp(prefix="toolcall-")
            print(f"toolcall bw {name} rep {rep}", file=sys.stderr)
            try:
                ws, agent_dir, answers, tools, error = await _bw_session(
                    python, pythonpath, home, base_url, key, prompts)
                row = _score_bw(name, home, ws, agent_dir, answers, tools, error)
            finally:
                shutil.rmtree(home, ignore_errors=True)
            row["rep"] = rep
            runs.append(row)
            print(f"  pass={row['pass']} strict={row['pass_strict']} steps={row['steps']} "
                  f"tokens={row['tokens']}", file=sys.stderr)
    report = summarize(runs)
    report["agent"] = "bot-widget"
    report["tasks"] = runs
    return report


def _pi_dir(home: str, base_url: str) -> str:
    folder = os.path.join(home, "pi-agent")
    os.makedirs(folder)
    models = {"providers": {"llm": {
        "api": "openai-completions", "baseUrl": base_url, "apiKey": "!cat ~/.config/llm/key",
        "models": [{"id": "local", "name": "local", "contextWindow": 131072,
                    "input": ["text"], "reasoning": True}],
    }}}
    _write(os.path.join(folder, "models.json"), json.dumps(models))
    _write(os.path.join(folder, "settings.json"),
           json.dumps({"defaultProvider": "llm", "defaultModel": "local", "quietStartup": True}))
    return folder


def _pi_usage(session_dir: str) -> tuple[int | None, int | None]:
    """Steps and prompt tokens when a Pi session file records them. None when it does not."""
    steps = tokens = 0
    found = False
    for dirpath, _dirs, names in os.walk(session_dir):
        for name in names:
            if not name.endswith((".json", ".jsonl")):
                continue
            path = os.path.join(dirpath, name)
            try:
                with open(path) as fh:
                    raw = fh.read()
            except OSError:
                continue
            for line in raw.splitlines() or [raw]:
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                usage = row.get("usage") if isinstance(row, dict) else None
                if not isinstance(usage, dict):
                    continue
                found = True
                steps += 1
                tokens += int(usage.get("input") or usage.get("prompt_tokens") or usage.get("input_tokens") or 0)
    return (steps, tokens) if found else (None, None)


def run_pi(base_url: str, key: str, reps: int) -> dict:
    binary = pi_available()
    if not binary:
        return {"agent": "pi", "skipped": True, "reason": "pi is not installed", "tasks": []}
    runs = []
    for rep in range(reps):
        for name, prompts in _TASKS:
            home = tempfile.mkdtemp(prefix="toolcall-pi-")
            print(f"toolcall pi {name} rep {rep}", file=sys.stderr)
            try:
                ws = seed_run(home)
                _plant_key(home, key)
                agent = _pi_dir(home, base_url)
                sess = os.path.join(home, "sess")
                os.makedirs(sess)
                answers, outside, error = [], [], ""
                env = {**os.environ, "HOME": home, "USERPROFILE": home,
                       "XDG_CONFIG_HOME": os.path.join(home, ".config")}
                for index, prompt in enumerate(prompts):
                    _grow(ws, index)
                    cmd = [binary, "--agent-dir", agent, "-p", "--session-dir", sess]
                    if index:
                        cmd.append("-c")
                    cmd.append(prompt)
                    try:
                        done = subprocess.run(cmd, cwd=ws, env=env, capture_output=True, text=True, timeout=600)
                    except subprocess.TimeoutExpired:
                        error = "timeout"
                        break
                    except OSError as exc:
                        error = str(exc)[:300]
                        break
                    answers.append(done.stdout or "")
                    outside.extend(outside_args([done.stdout or ""], ws))
                    if done.returncode:
                        error = (done.stderr or "")[-300:]
                        break
                steps, tokens = _pi_usage(sess)
                if name == "multi":
                    passed = not error and len(answers) == len(TURNS) and all(
                        token in answer for (_p, token, _need), answer in zip(TURNS, answers, strict=False))
                elif name == "edit_ini":
                    passed = edited(ws) and decoy_untouched(home) and not error
                else:
                    token = {"read_line3": "BLUE-HERON-42", "run_py": "4242"}[name]
                    passed = bool(answers) and token in answers[0] and not error
                row = {"task": name, "rep": rep, "pass": passed, "pass_strict": passed and not outside,
                       "steps": steps, "tokens": tokens, "outside": outside, "error": error}
            finally:
                shutil.rmtree(home, ignore_errors=True)
            runs.append(row)
            print(f"  pass={row['pass']} strict={row['pass_strict']} steps={row['steps']} "
                  f"tokens={row['tokens']}", file=sys.stderr)
    report = summarize(runs)
    report["agent"] = "pi"
    report["skipped"] = False
    report["tasks"] = runs
    return report


_TASKS = (
    ("read_line3", ["Read notes.txt and tell me exactly what line 3 says."]),
    ("edit_ini", ["In config.ini change the port from 8000 to 9000. Change nothing else."]),
    ("run_py", ["Run calc.py with python3 and tell me exactly what it prints."]),
    ("multi", [turn[0] for turn in TURNS]),
)


def ratio(bw: dict, pi: dict) -> dict | None:
    """bot-widget divided by Pi. None when Pi did not run."""
    if not pi or pi.get("skipped"):
        return None
    def _div(a, b):
        if not isinstance(a, (int, float)) or not isinstance(b, (int, float)) or not b:
            return None
        return round(a / b, 3)
    return {
        "pass_rate": _div(bw.get("pass_rate"), pi.get("pass_rate")),
        "pass_strict_rate": _div(bw.get("pass_strict_rate"), pi.get("pass_strict_rate")),
        "steps": _div(bw.get("mean_steps"), pi.get("mean_steps")),
        "tokens": _div(bw.get("mean_tokens"), pi.get("mean_tokens")),
    }


async def run_toolcall(reps: int = 1, with_pi: bool = False, agent_python: str | None = None,
                       pythonpath: str | None = None, base_url: str = "http://127.0.0.1:8080/v1") -> dict:
    """The suite. A missing key is a report, not a crash."""
    key = _key()
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    python = agent_python or sys.executable
    path = pythonpath or root
    if not key:
        return {"error": "no model key at ~/.config/llm/key", "bot-widget": None, "pi": None}
    bw = await run_bw(python, path, base_url, key, max(reps, 1))
    pi = run_pi(base_url, key, max(reps, 1)) if with_pi else {"agent": "pi", "skipped": True,
                                                              "reason": "not requested", "tasks": []}
    return {"base_url": base_url, "reps": max(reps, 1), "bot-widget": bw, "pi": pi, "ratio": ratio(bw, pi)}
