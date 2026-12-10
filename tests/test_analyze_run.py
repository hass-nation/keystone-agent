#!/usr/bin/env python3
"""Checks `scripts/analyze_run.py` against a fake run and artifact folder.

    .venv/Scripts/python.exe tests/test_analyze_run.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "analyze_run.py"


def fixture(base: Path) -> tuple[Path, Path]:
    """Builds a run folder and an artifacts folder with two graded tasks."""
    run = base / "runs" / "tune-20270101-1200"
    run.mkdir(parents=True)
    (run / "results.json").write_text(
        json.dumps(
            {
                "name": "keystone-agent",
                "model": "google-cloud/claude-opus-5-5",
                "score": 0.25,
                "tasks": [
                    {
                        "id": "alpha-task",
                        "score": 0.5,
                        "reward": 0.5,
                        "measured": True,
                        "status": "measured",
                        "seconds": 1800.0,
                        "tokens": {
                            "input": 12000,
                            "cache": 4000,
                            "output": 900,
                        },
                    },
                    {
                        "id": "beta-task",
                        "score": 0.0,
                        "measured": True,
                        "status": "graded, no reward",
                        "seconds": 900.0,
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    artifacts = base / "artifacts"
    alpha = artifacts / "alpha-task"
    (alpha / "files" / "out").mkdir(parents=True)
    (alpha / "files" / "out" / "report.md").write_text(
        "done\n", encoding="utf-8"
    )
    (alpha / "final_message.md").write_text(
        "Delivered report.md\n", encoding="utf-8"
    )
    beta = artifacts / "beta-task"
    (beta / "files" / "out").mkdir(parents=True)
    (beta / "files" / "out" / "solution.py").write_bytes(b"")
    return run, artifacts


def test_table(base: Path) -> None:
    """The table names both tasks, the mean, usage, and each failure class."""
    run, artifacts = fixture(base)
    out = base / "summary.md"
    csv_path = base / "summary.csv"
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            str(run),
            "--artifacts",
            str(artifacts),
            "--out",
            str(out),
            "--csv",
            str(csv_path),
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 0, proc.stderr
    for needle in (
        "alpha-task",
        "beta-task",
        "0.250",
        "12,000",
        "0.50",
        "ok",
        "empty deliverable",
    ):
        assert needle in proc.stdout, f"missing {needle!r} in table"
    assert out.is_file()
    assert "| Task |" in out.read_text(encoding="utf-8")
    assert csv_path.is_file()
    assert "alpha-task" in csv_path.read_text(encoding="utf-8")
    print("ok: table")


def test_missing(base: Path) -> None:
    """A missing run folder or results.json stops with exit 1 and one line."""
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(base / "absent")],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 1, proc.returncode
    assert "no run folder" in proc.stderr
    empty = base / "runs" / "empty"
    empty.mkdir(parents=True)
    proc = subprocess.run(
        [sys.executable, str(SCRIPT), str(empty)],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
    assert proc.returncode == 1, proc.returncode
    assert "no results.json" in proc.stderr
    print("ok: missing")


def main() -> int:
    """Runs both checks in a temporary folder."""
    with tempfile.TemporaryDirectory(prefix="analyze-run-") as tmp:
        base = Path(tmp)
        test_table(base)
        test_missing(base)
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
