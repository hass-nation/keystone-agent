#!/usr/bin/env python3
"""Summarizes one dev run: scores, usage, and failure classes.

The competition kit writes `runs/<name>-<time>/results.json` and exports each
graded task to `artifacts/<task>/` (`files/`, `final_message.md`, and sometimes
`trajectory.json`). This script reads both and prints Markdown, so the writeup
numbers come from the run instead of a hand count.

    python scripts/analyze_run.py runs/keystone-agent-20270101-1200
    python scripts/analyze_run.py runs/... --artifacts artifacts \\
        --out docs/figures/run_summary.md --csv docs/figures/run_summary.csv

The reader is tolerant of schema drift: it looks for dicts that carry an `id`
and a `score` (or `reward`), and for usage numbers by key name. A value it
cannot find prints as `-`; the script never raises on a missing number. It
exits 1 only when the run folder or its `results.json` cannot be read.

Failure classes, in the order they are tested: `not measured` (the run has a
row but no usable score), `no file` (no exported deliverable), `empty
deliverable` (files exist but hold no bytes), `no final message` (files scored
zero and no `final_message.md`), `scored zero`, and `ok`.
"""

from __future__ import annotations

import argparse
import csv
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Key names tried for each usage number, in order of preference.
USAGE_KEYS = {
    "calls": ("calls", "n_calls", "requests", "n_requests", "tool_calls", "steps"),
    "input": (
        "input_tokens",
        "n_input_tokens",
        "prompt_tokens",
        "n_prompt_tokens",
        "input",
    ),
    "output": (
        "output_tokens",
        "n_output_tokens",
        "completion_tokens",
        "n_completion_tokens",
        "output",
    ),
    "seconds": ("seconds", "wall_time", "duration", "elapsed", "agent_seconds"),
}
COLUMNS = ("task", "score", "calls", "input", "output", "hours", "failure")


@dataclass
class Row:
    """One task's score, usage, and failure class."""

    task: str
    score: float | None
    measured: bool
    calls: int | None
    input_tokens: int | None
    output_tokens: int | None
    seconds: float | None
    failure: str


def _number(value: Any) -> float | None:
    """Returns a finite float for a real number, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value != value or value in (float("inf"), float("-inf")):
        return None
    return float(value)


def _lookup(node: Any, names: tuple[str, ...], depth: int = 2) -> Any:
    """Finds the first scalar value stored under any of `names`."""
    if depth < 0:
        return None
    if isinstance(node, dict):
        for name in names:
            value = node.get(name)
            if value is not None and not isinstance(value, (dict, list)):
                return value
        for value in node.values():
            found = _lookup(value, names, depth - 1)
            if found is not None:
                return found
    elif isinstance(node, list):
        for value in node[:8]:
            found = _lookup(value, names, depth - 1)
            if found is not None:
                return found
    return None


def _task_rows(data: Any) -> dict[str, dict[str, Any]]:
    """Collects every task dictionary in the results tree, keyed by task id."""
    rows: dict[str, dict[str, Any]] = {}
    stack: list[Any] = [data]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            task_id = node.get("id")
            has_score = "score" in node or "reward" in node
            if (
                isinstance(task_id, str)
                and task_id
                and task_id not in rows
                and (has_score or "status" in node or "measured" in node)
            ):
                rows[task_id] = node
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)
    return rows


def _artifact_dir(artifacts: Path | None, task_id: str) -> Path | None:
    """Finds a task's exported folder, by exact name or by prefix."""
    if artifacts is None or not artifacts.is_dir():
        return None
    exact = artifacts / task_id
    if exact.is_dir():
        return exact
    for child in sorted(artifacts.iterdir()):
        if child.is_dir() and child.name.startswith(task_id):
            return child
    return None


def _trajectory_calls(path: Path) -> int | None:
    """Counts tool-call steps in an ATIF trajectory, if one was exported."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    steps = data.get("steps") if isinstance(data, dict) else None
    if not isinstance(steps, list):
        return None
    calls = 0
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step.get("tool_calls"):
            calls += len(step["tool_calls"])
    return calls


def _inspect(art_dir: Path | None) -> tuple[bool, int, int, int]:
    """Returns (found, files, bytes, final-message characters) for one task."""
    if art_dir is None:
        return False, 0, 0, 0
    root = art_dir / "files"
    if not root.is_dir():
        root = art_dir
    files = 0
    size = 0
    skip = {"final_message.md", "trajectory.json", "replay.json"}
    for path in root.rglob("*"):
        if not path.is_file() or path.name in skip:
            continue
        files += 1
        try:
            size += path.stat().st_size
        except OSError:
            pass
    message = 0
    text = art_dir / "final_message.md"
    if text.is_file():
        try:
            message = len(text.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            message = 0
    return True, files, size, message


def _failure(
    score: float | None,
    measured: bool,
    found: bool,
    files: int,
    size: int,
    message: int,
) -> str:
    """Classifies a zero into a cause the writeup can count."""
    if not measured or score is None:
        return "not measured"
    if score > 0:
        return "ok"
    if not found or files == 0:
        return "no file"
    if size == 0:
        return "empty deliverable"
    if message == 0:
        return "no final message"
    return "scored zero"


def _int(value: float | None) -> str:
    """Formats a count, or `-` when the run did not report one."""
    return "-" if value is None else f"{int(value):,}"


def _hours(seconds: float | None) -> str:
    """Formats a duration in hours, or `-`."""
    return "-" if seconds is None else f"{seconds / 3600:.2f}"


def _score(value: float | None, measured: bool) -> str:
    """Formats a score, or `-` for an unmeasured task."""
    if value is None or not measured:
        return "-"
    return f"{value:.3f}"


def collect(run_dir: Path, artifacts: Path | None) -> list[Row]:
    """Builds one row per task in the run, sorted by task id."""
    data = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
    found: dict[str, dict[str, Any]] = _task_rows(data)
    rows: list[Row] = []
    for task_id in sorted(found):
        node = found[task_id]
        score = _number(node.get("score"))
        if score is None:
            score = _number(node.get("reward"))
        measured = node.get("measured")
        measured = True if measured is None else bool(measured)
        calls: int | None = None
        raw_calls = _number(_lookup(node, USAGE_KEYS["calls"]))
        if raw_calls is not None:
            calls = int(raw_calls)
        art_dir = _artifact_dir(artifacts, task_id)
        art_found, files, size, message = _inspect(art_dir)
        if calls is None and art_dir is not None:
            calls = _trajectory_calls(art_dir / "trajectory.json")
        rows.append(
            Row(
                task=task_id,
                score=score,
                measured=measured,
                calls=calls,
                input_tokens=_int_or_none(_lookup(node, USAGE_KEYS["input"])),
                output_tokens=_int_or_none(_lookup(node, USAGE_KEYS["output"])),
                seconds=_number(_lookup(node, USAGE_KEYS["seconds"])),
                failure=_failure(
                    score, measured, art_found, files, size, message
                ),
            )
        )
    return rows


def _int_or_none(value: Any) -> int | None:
    """Converts a usage value to an integer count, or None."""
    number = _number(value)
    return None if number is None else int(number)


def render(rows: list[Row]) -> str:
    """Renders the Markdown table, the totals row, and the class counts."""
    lines = [
        "| Task | Score | Calls | Input tokens | Output tokens | Wall time (h) | Failure |",
        "|---|---:|---:|---:|---:|---:|---|",
    ]
    for row in rows:
        lines.append(
            f"| `{row.task}` | {_score(row.score, row.measured)} | "
            f"{_int(row.calls)} | {_int(row.input_tokens)} | "
            f"{_int(row.output_tokens)} | {_hours(row.seconds)} | "
            f"{row.failure} |"
        )
    measured = [r for r in rows if r.measured and r.score is not None]
    mean = sum(r.score for r in measured) / len(measured) if measured else None
    def total(get) -> str:
        values = [value for value in map(get, rows) if value is not None]
        return f"{int(sum(values)):,}" if values else "-"

    def total_hours() -> str:
        values = [r.seconds for r in rows if r.seconds is not None]
        return f"{sum(values) / 3600:.2f}" if values else "-"

    lines.append(
        f"| **Total / mean** | **{_score(mean, bool(measured))}** | "
        f"{total(lambda r: r.calls)} | {total(lambda r: r.input_tokens)} | "
        f"{total(lambda r: r.output_tokens)} | {total_hours()} | "
        f"**{len(measured)}/{len(rows)} measured** |"
    )
    counts: dict[str, int] = {}
    for row in rows:
        counts[row.failure] = counts.get(row.failure, 0) + 1
    lines += ["", "## Failure classes", "", "| Class | Tasks |", "|---|---:|"]
    for name in sorted(counts):
        lines.append(f"| {name} | {counts[name]} |")
    return "\n".join(lines) + "\n"


def write_csv(rows: list[Row], path: Path) -> None:
    """Writes the same rows as CSV, one header line and one line per task."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(COLUMNS)
        for row in rows:
            writer.writerow(
                [
                    row.task,
                    _score(row.score, row.measured),
                    _int(row.calls),
                    _int(row.input_tokens),
                    _int(row.output_tokens),
                    _hours(row.seconds),
                    row.failure,
                ]
            )


def main(argv: list[str] | None = None) -> int:
    """Runs the analyzer and returns a process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, help="run folder holding results.json")
    parser.add_argument(
        "--artifacts",
        type=Path,
        default=None,
        help="exported artifacts folder (default: artifacts next to the run)",
    )
    parser.add_argument("--out", type=Path, default=None, help="write the table here")
    parser.add_argument("--csv", type=Path, default=None, help="write the rows here")
    args = parser.parse_args(argv)

    if not args.run.is_dir():
        print(f"no run folder: {args.run}", file=sys.stderr)
        return 1
    if not (args.run / "results.json").is_file():
        print(f"no results.json in: {args.run}", file=sys.stderr)
        return 1
    artifacts = args.artifacts
    if artifacts is None:
        for candidate in (args.run.parent / "artifacts", Path("artifacts")):
            if candidate.is_dir():
                artifacts = candidate
                break
    try:
        rows = collect(args.run, artifacts)
    except (OSError, ValueError) as exc:
        print(f"cannot read {args.run / 'results.json'}: {exc}", file=sys.stderr)
        return 1
    if not rows:
        print(f"no task rows found in {args.run / 'results.json'}", file=sys.stderr)
        return 1
    table = render(rows)
    print(table, end="")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(table, encoding="utf-8")
        print(f"\nwrote {args.out}", file=sys.stderr)
    if args.csv:
        write_csv(rows, args.csv)
        print(f"wrote {args.csv}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
