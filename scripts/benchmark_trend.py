#!/usr/bin/env python3
"""ASCII trend chart from the roadmap/04-efficiency.md benchmark log.

Reads every `- YYYY-MM-DD HH:MM ...: KEEP|DROP|HELD passed A->B/N mean steps X->Y mean input_tokens ...`
line, plots the *after* passed score over time, and prints the last entries with
deltas. Run it after a gate so the owner sees whether the score improved or
degraded, not just the single verdict.
"""
import re
import sys

LOG = "roadmap/04-efficiency.md"
ENTRY = re.compile(
    r"^- (\d{4}-\d{2}-\d{2} \d{2}:\d{2}) .*?:.*?(KEEP|DROP|HELD) passed (\d+(?:\.\d+)?)->(\d+(?:\.\d+)?)/"
    r"(\d+) mean steps (\d+(?:\.\d+)?)->(\d+(?:\.\d+)?).*?mean input_tokens (\d+)->(\d+)"
)


def entries(path=LOG):
    out = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = ENTRY.match(line)
            if m:
                out.append(m.groups())
    return out


def plot(rows):
    if not rows:
        print("no benchmark entries in " + LOG)
        return
    vals = [float(r[3]) for r in rows]
    lo, hi = min(vals), max(vals)
    if hi == lo:
        hi = lo + 1
    height = 12
    grid = [[" "] * len(vals) for _ in range(height)]
    for i, v in enumerate(vals):
        y = height - 1 - round((v - lo) / (hi - lo) * (height - 1))
        grid[y][i] = {"KEEP": "*", "DROP": "x", "HELD": "o"}.get(rows[i][1], "?")
    print(f"benchmark trend: passed (after) over {len(vals)} gates, {lo:g}..{hi:g}")
    for y in range(height):
        label = lo + (height - 1 - y) / (height - 1) * (hi - lo)
        print(f"{label:>5.1f} |" + "".join(grid[y]))
    print("      |" + "".join("." if i % 10 else "+" for i in range(len(vals))))
    print("legend: * = KEEP, x = DROP, o = HELD; x-axis = time (gate order, date ticks below)")
    print("      |dates: " + " -> ".join(rows[i][0][:10] for i in range(0, len(rows), 10)))
    first = sum(vals[: len(vals) // 2]) / (len(vals) // 2)
    second = sum(vals[len(vals) // 2:]) / (len(vals) - len(vals) // 2)
    slope = sum((i - (len(vals) - 1) / 2) * (v - sum(vals) / len(vals)) for i, v in enumerate(vals)) / \
        sum((i - (len(vals) - 1) / 2) ** 2 for i in range(len(vals)))
    direction = "up" if slope > 0.05 else "down" if slope < -0.05 else "flat"
    print(f"trend over time: {direction} (slope {slope:+.3f}/gate; first half mean {first:.1f}, "
          f"second half mean {second:.1f}; first gate {rows[0][0]} score {vals[0]:g}, "
          f"last gate {rows[-1][0]} score {vals[-1]:g})")
    prev10 = sum(vals[-20:-10]) / 10
    last10 = sum(vals[-10:]) / 10
    print(f"recent: last 10 gates mean {last10:.1f} vs previous 10 mean {prev10:.1f} -> "
          f"{'down' if last10 < prev10 else 'up' if last10 > prev10 else 'flat'}")
    print()
    blocks = "\u2581\u2582\u2583\u2584\u2585\u2586\u2587\u2588"
    recent = rows[-20:]
    line = ""
    for r in recent:
        idx = min(len(blocks) - 1, round((float(r[3]) - lo) / (hi - lo) * (len(blocks) - 1)))
        line += blocks[idx]
    print(f"last 20 gates (sparkline, oldest->newest): {line}")
    print("last 20 gates:")
    for r in recent:
        date, verdict, before, after, total, steps_b, steps_a, tok_b, tok_a = r
        print(f"  {date} {verdict:4} passed {before}->{after}/{total} "
              f"steps {steps_b}->{steps_a} tokens {tok_b}->{tok_a}")
    print()
    print("note: a DROP gate was already reset locally; only KEEP gates were pushed to main.")


if __name__ == "__main__":
    plot(entries(sys.argv[1] if len(sys.argv) > 1 else LOG))
