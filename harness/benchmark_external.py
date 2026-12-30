"""External-validation pilot: SWE-bench Lite and Terminal-Bench subsets.

Periodic only, never part of the normal (fast, offline) live run. The pilot is
gated twice: ``python -m harness.benchmark --external`` and
``HARNESS_EXTERNAL_PILOT=1``. Without the env flag nothing here touches a
model, a dataset, or the network.

The reporting math is pure: ``summarize_external_runs`` takes per-run
results (``ok``, ``steps``, ``input_tokens``) and reports pass@1 (first run
per task), median steps and input tokens over all runs, and the flip rate
between consecutive runs of the same task. Real dataset execution is an
injected ``runner`` callable, so tests exercise the math with fixtures and
no model calls.
"""

from __future__ import annotations

import os
import statistics

PILOT_SEED = 1
PILOT_TEMPERATURE = 0.7
PILOT_REPS = 5
PILOT_ENV = "HARNESS_EXTERNAL_PILOT"
SUBSETS = ("swe-bench-lite", "terminal-bench")


def external_pilot_enabled() -> bool:
    return os.environ.get(PILOT_ENV) == "1"


def _median(values):
    try:
        return round(statistics.median(values))
    except statistics.StatisticsError:
        return 0


def summarize_external_runs(runs_by_task, reps=PILOT_REPS):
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
    return {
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


def run_external_pilot(tasks, runner, reps=PILOT_REPS, seed=PILOT_SEED, temperature=PILOT_TEMPERATURE):
    """Run *runner* for every task ``reps`` times and summarize the runs.

    ``tasks`` is a list of ``(subset, task_id)`` pairs; ``runner(subset,
    task_id, rep, seed, temperature)`` must return a dict with ``ok``,
    ``steps`` and ``input_tokens``. The pilot refuses to run at all when the
    env flag is off, so a stray call can never spend model time.
    """
    if not external_pilot_enabled():
        raise RuntimeError(f"external pilot disabled: set {PILOT_ENV}=1 to run it")
    if reps < 5:
        raise ValueError("external pilot needs at least 5 runs per task")
    runs_by_task = {}
    for subset, task_id in tasks:
        if subset not in SUBSETS:
            raise ValueError(f"unknown external subset: {subset!r}")
        runs_by_task[task_id] = [
            runner(subset, task_id, rep, seed, temperature) for rep in range(reps)
        ]
    return summarize_external_runs(runs_by_task, reps=reps)


def main(argv=None):
    """Separate entrypoint: ``python -m harness.benchmark_external``.

    With the env flag off this returns a gated error dict and does no work.
    With it on, dataset execution still needs a concrete loader/runner wired
    in by the caller; this entrypoint reports that instead of inventing one.
    """
    import argparse
    import json
    import sys

    parser = argparse.ArgumentParser(description="External pilot (gated, periodic only)")
    parser.add_argument("--json", action="store_true", help="Print the gate result as JSON")
    args = parser.parse_args(argv)
    if not external_pilot_enabled():
        result = {"error": f"external pilot disabled: set {PILOT_ENV}=1 (periodic only)"}
    else:
        result = {"error": "external pilot enabled, but no dataset loader is configured; "
                            "call run_external_pilot with a runner"}
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        print(result["error"], file=sys.stderr)
    return result


if __name__ == "__main__":
    main()
