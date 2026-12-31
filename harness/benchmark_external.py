"""External-validation pilot: SWE-bench Lite and Terminal-Bench subsets.

Periodic only, never part of the normal (fast, offline) live run. The pilot is
gated twice: ``python -m harness.benchmark --external`` and
``HARNESS_EXTERNAL_PILOT=1``. Without the env flag nothing here touches a
model, a dataset, or the network.

Datasets are local files only (no download): point ``HARNESS_EXTERNAL_DATASETS``
at a directory holding ``swe-bench-lite.jsonl`` and/or ``terminal-bench.jsonl``.
Each line is one task record::

    {"subset": "swe-bench-lite", "task_id": "...", "prompt": "...",
     "files": {"path": "file content", ...},
     "check": {"command": ["python", "-m", "unittest", "test_x"], "expect": ""}}

``files`` is the starting workspace (for SWE-bench Lite: the repo files the
test needs); ``check`` re-runs a real command after the agent's turn and the
task passes only when it exits 0 and prints ``expect`` (when set). The model
is fixed: ``HARNESS_PILOT_MODEL`` names the one model every rep must use, and
``run_external_pilot`` refuses a different one.

The reporting math is pure: ``summarize_external_runs`` takes per-run
results (``ok``, ``steps``, ``input_tokens``) and reports pass@1 (first run
per task), median steps and input tokens over all runs, and the flip rate
between consecutive runs of the same task. Tests exercise the math and the
loader with fixtures and no model calls; the real runner
(``make_external_runner``) drives the agent in a temp workspace per rep.
"""

from __future__ import annotations

import asyncio
import json
import os
import statistics
import subprocess
import sys

PILOT_SEED = 1
PILOT_TEMPERATURE = 0.7
PILOT_REPS = 5
PILOT_ENV = "HARNESS_EXTERNAL_PILOT"
DATASETS_ENV = "HARNESS_EXTERNAL_DATASETS"
MODEL_ENV = "HARNESS_PILOT_MODEL"
SUBSETS = ("swe-bench-lite", "terminal-bench")
_SUBSET_FILES = {"swe-bench-lite": "swe-bench-lite.jsonl", "terminal-bench": "terminal-bench.jsonl"}


def external_pilot_enabled() -> bool:
    return os.environ.get(PILOT_ENV) == "1"


def pilot_model_name() -> str:
    """The one fixed model name for the pilot, or '' when not pinned."""
    return (os.environ.get(MODEL_ENV) or "").strip()


def _median(values):
    try:
        return round(statistics.median(values))
    except statistics.StatisticsError:
        return 0


def summarize_external_runs(runs_by_task, reps=PILOT_REPS, model=None):
    """Summarize ``{task_id: [run, ...]}`` into pass@1, medians and flip rate.

    ``runs_by_task`` maps a task id to its runs in order; each run is a dict
    with ``ok``, ``steps`` and ``input_tokens``. ``pass@1`` is the share of
    tasks whose first run passed. The flip rate is the share of consecutive
    run pairs (rep i -> rep i+1, same task) whose ``ok`` changed. Raises
    ``ValueError`` when any task has fewer than ``reps`` runs.
    """
    if reps < 5:
        raise ValueError("external pilot needs at least 5 runs per task")
    per_task = {}
    all_steps, all_tokens = [], []
    flips = comparisons = 0
    first_passes = 0
    for task_id, runs in runs_by_task.items():
        if len(runs) < reps:
            raise ValueError(f"{task_id}: {len(runs)} runs, need at least {reps}")
        runs = runs[:reps]
        first_passes += bool(runs[0].get("ok"))
        task_flips = sum(1 for a, b in zip(runs, runs[1:], strict=False)
                         if bool(a.get("ok")) != bool(b.get("ok")))
        flips += task_flips
        comparisons += len(runs) - 1
        per_task[task_id] = {
            "pass@1": bool(runs[0].get("ok")),
            "pass_rate": round(sum(bool(r.get("ok")) for r in runs) / len(runs), 4),
            "flips": task_flips,
            "median_steps": _median(r.get("steps", 0) for r in runs),
            "median_input_tokens": _median(r.get("input_tokens", 0) for r in runs),
        }
        all_steps.extend(r.get("steps", 0) for r in runs)
        all_tokens.extend(r.get("input_tokens", 0) for r in runs)
    n_tasks = len(per_task)
    report = {
        "suite": "external-pilot",
        "seed": PILOT_SEED,
        "temperature": PILOT_TEMPERATURE,
        "reps": reps,
        "n_tasks": n_tasks,
        "pass@1": round(first_passes / n_tasks, 4) if n_tasks else 0.0,
        "median_steps": _median(all_steps),
        "median_input_tokens": _median(all_tokens),
        "flip_rate": round(flips / comparisons, 4) if comparisons else 0.0,
        "per_task": per_task,
    }
    if model is not None:
        report["model"] = model
    return report


def run_external_pilot(tasks, runner, reps=PILOT_REPS, seed=PILOT_SEED,
                       temperature=PILOT_TEMPERATURE, model=None):
    """Run *runner* for every task ``reps`` times and summarize the runs.

    ``tasks`` is a list of ``(subset, task_id)`` pairs; ``runner(subset,
    task_id, rep, seed, temperature)`` must return a dict with ``ok``,
    ``steps`` and ``input_tokens``. The pilot refuses to run at all when the
    env flag is off, so a stray call can never spend model time. When
    ``HARNESS_PILOT_MODEL`` is set, ``model`` must name that same model.
    """
    if not external_pilot_enabled():
        raise RuntimeError(f"external pilot disabled: set {PILOT_ENV}=1 to run it")
    if reps < 5:
        raise ValueError("external pilot needs at least 5 runs per task")
    pinned = pilot_model_name()
    if pinned and model is not None and model != pinned:
        raise ValueError(f"external pilot model must be {pinned!r}, got {model!r}")
    runs_by_task = {}
    for subset, task_id in tasks:
        if subset not in SUBSETS:
            raise ValueError(f"unknown external subset: {subset!r}")
        runs_by_task[task_id] = [
            runner(subset, task_id, rep, seed, temperature) for rep in range(reps)
        ]
    return summarize_external_runs(runs_by_task, reps=reps, model=model)


# ── Dataset loading (local files only) ─────────────────────────────────


def _validate_record(record, subset, source):
    if not isinstance(record, dict):
        raise ValueError(f"{source}: task record is not an object")
    task_id = record.get("task_id") or record.get("id")
    if record.get("subset") != subset:
        raise ValueError(f"{source}: record {task_id!r} has subset {record.get('subset')!r}, expected {subset!r}")
    if not task_id:
        raise ValueError(f"{source}: record missing task_id")
    if not record.get("prompt"):
        raise ValueError(f"{source}: {task_id} missing prompt")
    if not isinstance(record.get("files"), dict) or not record["files"]:
        raise ValueError(f"{source}: {task_id} needs a non-empty files dict")
    check = record.get("check")
    if not isinstance(check, dict) or not check.get("command"):
        raise ValueError(f"{source}: {task_id} needs check.command")
    return {**record, "task_id": task_id, "subset": subset}


def _read_records(path, subset):
    text = path.read_text()
    if text.lstrip().startswith("["):
        return [_validate_record(r, subset, str(path)) for r in json.loads(text)]
    records = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            records.append(_validate_record(json.loads(line), subset, f"{path}:{lineno}"))
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path}:{lineno}: invalid JSON: {exc}") from exc
    return records


def load_external_tasks(directory=None):
    """Load task records from a local directory (``HARNESS_EXTERNAL_DATASETS``).

    Reads ``swe-bench-lite.jsonl`` and ``terminal-bench.jsonl`` when present
    and returns the records in that order. Raises ``FileNotFoundError``
    when the directory or both files are missing, and ``ValueError`` for a
    malformed or duplicate record. No network is involved.
    """
    from pathlib import Path

    directory = directory or (os.environ.get(DATASETS_ENV) or "").strip()
    if not directory:
        raise FileNotFoundError(f"no dataset directory: set {DATASETS_ENV} to a local directory")
    base = Path(directory)
    if not base.is_dir():
        raise FileNotFoundError(f"dataset directory not found: {directory}")
    records, seen = [], set()
    for subset in SUBSETS:
        path = base / _SUBSET_FILES[subset]
        if not path.is_file():
            continue
        for record in _read_records(path, subset):
            if record["task_id"] in seen:
                raise ValueError(f"duplicate external task id: {record['task_id']}")
            seen.add(record["task_id"])
            records.append(record)
    if not records:
        raise FileNotFoundError(
            f"no dataset files in {directory}: expected {_SUBSET_FILES['swe-bench-lite']} and/or {_SUBSET_FILES['terminal-bench']}")
    return records


def tasks_from_records(records):
    return [(record["subset"], record["task_id"]) for record in records]


# ── Real runner: drive the agent in a temp workspace per rep ──────────


def _record_check(record):
    def check(folder, answer):
        command = [sys.executable if part == "python" else part for part in record["check"]["command"]]
        try:
            result = subprocess.run(command, cwd=folder, capture_output=True, text=True, timeout=120)
        except Exception as exc:
            return f"could not run check: {exc}"
        if result.returncode != 0:
            return f"check exited {result.returncode}: {(result.stderr or result.stdout).strip()[:200]}"
        expect = record["check"].get("expect") or ""
        if expect and expect not in (result.stdout or ""):
            return f"check did not print {expect!r}"
        return ""

    return check


def make_external_runner(model, records):
    """Build a ``run_external_pilot`` runner that runs the agent per rep.

    Each call writes the record's ``files`` into a fresh temp workspace, runs
    one agent turn with the record's ``prompt`` (permission allowed, the same
    ``_live_workspace`` path as the coding-fix suite) and passes only when the
    record's ``check`` command succeeds afterwards. The returned dict carries
    ``ok``/``steps``/``input_tokens`` from the shared metrics.
    """
    by_key = {(record["subset"], record["task_id"]): record for record in records}

    def runner(subset, task_id, rep, seed, temperature):
        from harness.benchmark_live import _live_workspace, _write

        record = by_key[(subset, task_id)]

        def setup(folder):
            _write(folder, **record["files"])

        async def run():
            return await _live_workspace(model, setup, record["prompt"], _record_check(record))

        result = asyncio.run(run())
        return {"ok": bool(result.get("ok")), "steps": int(result.get("steps") or 0),
                "input_tokens": int(result.get("input_tokens") or 0),
                "output_tokens": int(result.get("output_tokens") or 0)}

    return runner


def main(argv=None, *, tasks=None, runner=None, records=None, model=None):
    """Separate entrypoint: ``python -m harness.benchmark_external``.

    With the env flag off this returns a gated error dict and does no work.
    With it on and no injected runner, it loads the local datasets, fixes the
    model (``HARNESS_PILOT_MODEL`` must match the env model's name) and runs
    the real agent runner. Injected ``tasks``/``runner``/``model`` are for
    tests; a dataset load failure is reported, not raised.
    """
    import argparse
    import json as _json

    parser = argparse.ArgumentParser(description="External pilot (gated, periodic only)")
    parser.add_argument("--json", action="store_true", help="Print the result as JSON")
    args = parser.parse_args(argv)

    def emit(result):
        if args.json:
            print(_json.dumps(result, indent=2))
        elif "error" in result:
            print(result["error"], file=sys.stderr)
        else:
            print(f"external pilot: pass@1={result['pass@1']} n={result['n_tasks']} "
                  f"median_steps={result['median_steps']} "
                  f"median_input_tokens={result['median_input_tokens']} "
                  f"flip_rate={result['flip_rate']}")
        return result

    if not external_pilot_enabled():
        return emit({"error": f"external pilot disabled: set {PILOT_ENV}=1 (periodic only)"})
    if tasks is None:
        try:
            records = records if records is not None else load_external_tasks()
        except (FileNotFoundError, ValueError) as exc:
            return emit({"error": f"external pilot dataset load failed: {exc}"})
        tasks = tasks_from_records(records)
    if runner is None:
        if model is None:
            try:
                from harness.benchmark_live import _model_from_env

                model = _model_from_env()
            except SystemExit as exc:
                return emit({"error": f"external pilot dataset loaded ({len(tasks)} tasks) but no model: {exc}"})
            except Exception as exc:
                return emit({"error": f"external pilot dataset loaded ({len(tasks)} tasks) but model setup failed: {exc}"})
        runner = make_external_runner(model, records if records is not None else [])
    model_name = getattr(model, "model", "") if model is not None else None
    pinned = pilot_model_name()
    if pinned and model_name and model_name != pinned:
        return emit({"error": f"external pilot model must be {pinned!r}, got {model_name!r}"})
    try:
        return emit(run_external_pilot(tasks, runner, model=model_name))
    except (RuntimeError, ValueError) as exc:
        return emit({"error": str(exc)})


if __name__ == "__main__":
    main()
