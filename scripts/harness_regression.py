#!/usr/bin/env python3
"""Harness regression runner: 5 live runs of the 10-task harness benchmark.

Standalone (stdlib only) so a ``~/dotfiles/loop/`` command routine can run it
without an LLM call:

    python3 scripts/harness_regression.py [--force] [--reps 5]

It runs ``python -m harness.benchmark --live`` ``--reps`` times, aggregates
the reports against the recorded baseline (46/50 on glimmer), and saves a
compact JSON and markdown summary under ``~/.local/share/llm/benchmarks/``.
State (last benchmarked SHA, last run time) lives in
``harness-regression-state.json`` in the same folder: with no ``--force`` it
skips when the HEAD SHA is unchanged and less than a week has passed.
It exits 1 and runs ``--wake-command`` only when the pass rate drops below
the baseline or the median latency rises more than ``--latency-rise``
(default 25%) over the baseline's median (if known) or the previous run.
"""

import argparse
import json
import os
import statistics
import subprocess
import sys
import tempfile
from datetime import datetime
from pathlib import Path

BASELINE = {"passed": 46, "total": 50, "model": "glimmer"}
WEEK_SECONDS = 7 * 86400
DEFAULT_LATENCY_RISE = 1.25  # 25% slower median latency counts as a regression.


def default_out_dir() -> Path:
    return Path.home() / ".local/share/llm/benchmarks"


def current_sha(repo_root: Path) -> str:
    result = subprocess.run(
        ["git", "-C", str(repo_root), "rev-parse", "HEAD"],
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode != 0:
        raise RuntimeError(f"git rev-parse HEAD failed: {result.stderr.strip()}")
    return result.stdout.strip()


def load_state(out_dir: Path) -> dict:
    try:
        return json.loads((out_dir / "harness-regression-state.json").read_text())
    except (OSError, json.JSONDecodeError):
        return {}


def save_state(out_dir: Path, state: dict) -> None:
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "harness-regression-state.json").write_text(json.dumps(state, indent=2) + "\n")


def should_run(sha: str, state: dict, now: float, force: bool = False) -> bool:
    """Run when forced, first time, on a new SHA, or a week after the last run."""
    if force or not state.get("last_sha"):
        return True
    if sha != state["last_sha"]:
        return True
    return now - float(state.get("last_run_epoch") or 0) >= WEEK_SECONDS


def aggregate_reports(reports: list[dict]) -> dict:
    """Pool every task of every rep into one compact summary."""
    tasks = [t for report in reports for t in report.get("tasks", [])]
    passed = sum(1 for t in tasks if t.get("ok"))
    return {
        "reps": len(reports),
        "total": len(tasks),
        "passed": passed,
        "pass_rate": round(passed / len(tasks), 4) if tasks else 0.0,
        "median_total_ms": _median(t.get("total_ms") or 0 for t in tasks),
        "median_first_ms": _median(t.get("first_ms") or 0 for t in tasks),
        "median_input_tokens": _median(t.get("input_tokens") or 0 for t in tasks),
        "model": (reports[0].get("model") or {}).get("model", "") if reports else "",
    }


def _median(values):
    try:
        return round(statistics.median(values))
    except statistics.StatisticsError:
        return 0


def evaluate(stats: dict, baseline: dict, previous: dict | None = None,
             latency_rise: float = DEFAULT_LATENCY_RISE) -> tuple[bool, list[str]]:
    """Alert when the pass rate drops below baseline or latency regresses."""
    reasons = []
    base_rate = baseline.get("passed", 0) / baseline["total"] if baseline.get("total") else 0
    if stats["total"] and stats["pass_rate"] < base_rate:
        reasons.append(
            f"pass rate {stats['passed']}/{stats['total']} below baseline "
            f"{baseline.get('passed')}/{baseline.get('total')} ({baseline.get('model', '')})")
    reference = baseline.get("median_total_ms") or (previous or {}).get("median_total_ms")
    if reference and stats["median_total_ms"] > reference * latency_rise:
        reasons.append(
            f"median latency {stats['median_total_ms']} ms over {reference} ms "
            f"(>{latency_rise:.0%} rise)")
    return bool(reasons), reasons


def collect_reports(reps, runner=subprocess.run, python_exe=sys.executable,
                    repo_root=None, seed=None, timeout=3600):
    """Run the live benchmark ``reps`` times; return the parsed reports."""
    reports = []
    for _ in range(reps):
        with tempfile.NamedTemporaryFile(suffix=".json", delete=False) as tmp:
            tmp_path = tmp.name
        cmd = [python_exe, "-m", "harness.benchmark", "--live", "--json",
               "--out", tmp_path]
        if seed is not None:
            cmd += ["--seed", str(seed)]
        try:
            result = runner(cmd, capture_output=True, text=True, timeout=timeout,
                            cwd=str(repo_root) if repo_root else None)
            if result.returncode != 0:
                raise RuntimeError(
                    f"harness.benchmark --live failed ({result.returncode}): "
                    f"{(getattr(result, 'stderr', '') or '')[:200]}")
            reports.append(json.loads(Path(tmp_path).read_text()))
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
    return reports


def render_markdown(summary: dict) -> str:
    alert = "REGRESSION" if summary["alert"] else "ok"
    lines = [
        "# Harness regression benchmark",
        "",
        f"- Date: {summary['run_at']} · SHA: `{summary['sha']}`",
        f"- Model: {summary.get('model') or 'unknown'} · Reps: {summary['reps']}",
        f"- Pass: **{summary['passed']}/{summary['total']}** "
        f"({summary['pass_rate']:.0%}) vs baseline "
        f"{summary['baseline'].get('passed')}/{summary['baseline'].get('total')} "
        f"({summary['baseline'].get('model', '')})",
        f"- Median latency: {summary['median_total_ms']} ms "
        f"(first: {summary['median_first_ms']} ms, "
        f"input tokens: {summary['median_input_tokens']})",
        f"- Verdict: **{alert}**",
    ]
    if summary["reasons"]:
        lines += ["", "Reasons:"] + [f"- {reason}" for reason in summary["reasons"]]
    return "\n".join(lines) + "\n"


def write_summary(summary: dict, out_dir: Path, run_at: datetime) -> tuple[Path, Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = run_at.strftime("%Y%m%d-%H%M%S")
    json_path = out_dir / f"harness-regression-{stamp}.json"
    md_path = out_dir / f"harness-regression-{stamp}.md"
    json_path.write_text(json.dumps(summary, indent=2) + "\n")
    md_path.write_text(render_markdown(summary))
    (out_dir / "harness-regression-latest.json").write_text(json_path.read_text())
    (out_dir / "harness-regression-latest.md").write_text(md_path.read_text())
    return json_path, md_path


def run_regression(out_dir, repo_root=None, sha=None, reps=5, runner=subprocess.run,
                   wake_runner=subprocess.run, wake_command=None, force=False,
                   now=None, baseline=None, seed=None, timeout=3600,
                   python_exe=None, latency_rise=DEFAULT_LATENCY_RISE):
    """Run unless skipped; save summary and state; wake only on a regression.

    Returns a dict with ``status`` (``skipped``/``ran``/``error``), the summary
    when one was written, and the alert flag.
    """
    baseline = baseline or BASELINE
    run_at = now or datetime.now()
    sha = sha if sha is not None else current_sha(repo_root or Path.cwd())
    state = load_state(out_dir)
    if not should_run(sha, state, run_at.timestamp(), force=force):
        return {"status": "skipped", "sha": sha, "alert": False}
    python_exe = python_exe or _repo_python(repo_root) or sys.executable
    try:
        reports = collect_reports(reps, runner=runner, python_exe=python_exe,
                                 repo_root=repo_root, seed=seed, timeout=timeout)
    except (OSError, RuntimeError, json.JSONDecodeError) as exc:
        return {"status": "error", "sha": sha, "alert": False, "error": str(exc)}
    stats = aggregate_reports(reports)
    alert, reasons = evaluate(stats, baseline, previous=state or None,
                              latency_rise=latency_rise)
    summary = {"run_at": run_at.isoformat(timespec="seconds"), "sha": sha,
               "baseline": baseline, "alert": alert, "reasons": reasons, **stats}
    json_path, md_path = write_summary(summary, out_dir, run_at)
    save_state(out_dir, {"last_sha": sha, "last_run_epoch": run_at.timestamp(),
                         "last_run_at": summary["run_at"], "passed": stats["passed"],
                         "total": stats["total"],
                         "median_total_ms": stats["median_total_ms"]})
    if alert and wake_command:
        wake_runner([wake_command, str(md_path), str(json_path)],
                   capture_output=True, text=True, timeout=60)
    return {"status": "ran", "sha": sha, "alert": alert, "summary": summary,
            "json_path": str(json_path), "md_path": str(md_path)}


def _repo_python(repo_root: Path | None) -> str | None:
    candidate = (repo_root or Path.cwd()) / ".venv/bin/python"
    return str(candidate) if candidate.is_file() else None


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Harness regression benchmark runner")
    parser.add_argument("--out-dir", default=str(default_out_dir()),
                        help="Where JSON/markdown summaries go (default: ~/.local/share/llm/benchmarks)")
    parser.add_argument("--repo", default="", help="Repo root (default: the checkout holding this script)")
    parser.add_argument("--reps", type=int, default=5, help="Live runs of the 10-task benchmark")
    parser.add_argument("--force", action="store_true", help="Run even if the SHA is unchanged and it is not a week old")
    parser.add_argument("--seed", type=int, default=None, help="Seed passed to each live run")
    parser.add_argument("--timeout", type=int, default=3600, help="Seconds per live run")
    parser.add_argument("--python", default="", help="Python running harness.benchmark (default: repo .venv, else this Python)")
    parser.add_argument("--baseline-json", default="", help="JSON file overriding the recorded baseline")
    parser.add_argument("--latency-rise", type=float, default=DEFAULT_LATENCY_RISE,
                       help="Median-latency rise that counts as a regression (default 1.25)")
    parser.add_argument("--wake-command", default="", help="Command run with the markdown and JSON paths, only on a regression")
    args = parser.parse_args(argv)

    repo_root = Path(args.repo) if args.repo else Path(__file__).resolve().parents[1]
    baseline = BASELINE
    if args.baseline_json:
        try:
            baseline = json.loads(Path(args.baseline_json).read_text())
        except (OSError, json.JSONDecodeError) as exc:
            print(f"cannot read --baseline-json: {exc}", file=sys.stderr)
            return 2
    result = run_regression(
        Path(args.out_dir).expanduser(), repo_root=repo_root, reps=args.reps,
        wake_command=args.wake_command or None, force=args.force, seed=args.seed,
        timeout=args.timeout, python_exe=args.python or None, baseline=baseline,
        latency_rise=args.latency_rise)
    if result["status"] == "skipped":
        print(f"skipped: already benchmarked {result['sha']} (use --force to rerun)")
        return 0
    if result["status"] == "error":
        print(f"benchmark failed: {result['error']}", file=sys.stderr)
        return 2
    print(f"{result['md_path']} — {result['summary']['passed']}/{result['summary']['total']} "
          f"({result['summary']['pass_rate']:.0%}), {'REGRESSION' if result['alert'] else 'ok'}")
    return 1 if result["alert"] else 0


if __name__ == "__main__":
    sys.exit(main())
