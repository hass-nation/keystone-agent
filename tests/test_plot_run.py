#!/usr/bin/env python3
"""Checks `scripts/plot_run.py` against fake runs.

    .venv/bin/python tests/test_plot_run.py

Builds a run folder that `scripts/analyze_run.py` accepts, draws both figures,
and asserts the PNG files open at the expected size. Needs no Docker and no
paid model.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "scripts"
SCRIPT = SCRIPTS / "plot_run.py"
sys.path.insert(0, str(SCRIPTS))

import analyze_run  # noqa: E402
import plot_run  # noqa: E402

FAILURES: list[str] = []


def check(name: str, condition: bool, detail: str = "") -> None:
    """Prints one result line and records a failure."""
    print(("PASS  " if condition else "FAIL  ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def fixture(base: Path, with_tokens: bool = True) -> Path:
    """Writes a run folder with three tasks, one of them a zero score."""
    run = base / "runs" / ("tune-20270101-1200" if with_tokens else "plain-20270101-1200")
    run.mkdir(parents=True)
    tasks = [
        {"id": "alpha-task", "score": 0.75, "measured": True, "status": "measured"},
        {"id": "beta-task", "score": 0.0, "measured": True, "status": "graded"},
        {"id": "gamma-task", "score": 0.25, "measured": True, "status": "measured"},
    ]
    if with_tokens:
        for task, input_tokens, output_tokens in zip(
            tasks, (42000, 9000, 61000), (1800, 400, 2400)
        ):
            task["input_tokens"] = input_tokens
            task["output_tokens"] = output_tokens
    (run / "results.json").write_text(
        json.dumps({"name": "keystone-agent", "tasks": tasks}), encoding="utf-8"
    )
    (base / "artifacts").mkdir(exist_ok=True)
    return run


def test_figures(base: Path) -> None:
    """Both figures open at the canvas size and hold more than 2 KB."""
    run = fixture(base)
    rows = analyze_run.collect(run, base / "artifacts")
    check("three task rows read", len(rows) == 3, str(len(rows)))
    out = base / "figures"
    first = plot_run.scatter_png(rows, out / "score_vs_cost.png")
    second = plot_run.bars_png(rows, out / "failure_breakdown.png")
    for path in (first, second):
        check(f"{path.name} written", path.is_file(), str(path))
        if not path.is_file():
            continue
        check(f"{path.name} over 2 KB", path.stat().st_size > 2048, str(path.stat().st_size))
        with Image.open(path) as image:
            check(f"{path.name} opens at canvas size", image.size == plot_run.CANVAS, str(image.size))
            check(f"{path.name} is not blank", len(set(image.convert("L").getdata())) > 4)
    check(
        "last figure reported",
        plot_run.main([str(run), "--artifacts", str(base / "artifacts"), "--out-dir", str(out)]) == 0,
    )


def test_counts(base: Path) -> None:
    """The bar chart counts the classes the analyzer names, most common first."""
    rows = analyze_run.collect(fixture(base / "counts"), base / "counts" / "artifacts")
    counts = plot_run.bar_counts(rows)
    names = [name for name, _ in counts]
    check("every measured task has a class", sum(count for _, count in counts) == 3, str(counts))
    check("classes are sorted by count", names[0] == "ok", str(names))


def test_no_tokens(base: Path) -> None:
    """A run without usage still writes Figure 2, with a note instead of points."""
    run = fixture(base / "plain", with_tokens=False)
    rows = analyze_run.collect(run, base / "plain" / "artifacts")
    check("no task reports tokens", all(plot_run._tokens(row) == 0 for row in rows))
    path = plot_run.scatter_png(rows, base / "plain" / "score_vs_cost.png")
    check("figure without tokens is written", path.is_file() and path.stat().st_size > 2048)
    empty = plot_run.bars_png([], base / "plain" / "failure_breakdown.png")
    check("bar chart without tasks is written", empty.is_file() and empty.stat().st_size > 2048)


def test_missing(base: Path) -> None:
    """A missing run folder or results.json exits 1."""
    absent = subprocess.run(
        [sys.executable, str(SCRIPT), str(base / "absent")],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    check("missing folder exits 1", absent.returncode == 1, str(absent.returncode))
    check("missing folder is named", "no run folder" in absent.stderr, absent.stderr)
    empty = base / "runs" / "empty"
    empty.mkdir(parents=True)
    without = subprocess.run(
        [sys.executable, str(SCRIPT), str(empty)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    check("missing results.json exits 1", without.returncode == 1, str(without.returncode))
    check("missing results.json is named", "no results.json" in without.stderr, without.stderr)


def test_cli(base: Path) -> None:
    """The CLI writes both figures into --out-dir and prints their paths."""
    run = fixture(base / "cli")
    out = base / "cli" / "docs" / "figures"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            str(run),
            "--artifacts",
            str(base / "cli" / "artifacts"),
            "--out-dir",
            str(out),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    check("cli exits 0", proc.returncode == 0, proc.stderr)
    for name in ("score_vs_cost.png", "failure_breakdown.png"):
        check(f"cli wrote {name}", (out / name).is_file(), proc.stderr)
        check(f"cli printed {name}", name in proc.stdout, proc.stdout)


def main() -> int:
    """Runs every check in one temporary folder."""
    with tempfile.TemporaryDirectory(prefix="plot-run-") as tmp:
        base = Path(tmp)
        test_figures(base)
        test_counts(base)
        test_no_tokens(base)
        test_missing(base)
        test_cli(base)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed: {FAILURES}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
