#!/usr/bin/env python3
"""Checks `scripts/replay.py` against a fake exported trajectory.

    python tests/test_replay.py
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "replay.py"

FAILURES: list[str] = []
LONG_TEXT = "The pump curve shows the duty point. " * 80


def check(name: str, condition: bool, detail: str = "") -> None:
    """Records one check and prints its result."""
    print(("PASS  " if condition else "FAIL  ") + name + (f"  [{detail}]" if detail and not condition else ""))
    if not condition:
        FAILURES.append(name)


def fixture(base: Path) -> Path:
    """Writes a trajectory with an assistant turn, a call, a result, and a bad step."""
    path = base / "artifacts" / "cooling-water-flush-plan" / "trajectory.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "task": "cooling-water-flush-plan",
                "steps": [
                    {
                        "role": "assistant",
                        "content": "I will list the deliverable folder first.",
                        "tool_calls": [
                            {
                                "id": "c1",
                                "function": {
                                    "name": "bash",
                                    "arguments": "{\"command\": \"ls out\"}",
                                },
                            }
                        ],
                    },
                    {"role": "tool", "content": "report.md\nnotes.txt"},
                    {"role": "assistant", "content": LONG_TEXT},
                    "this step is not an object",
                ],
            }
        ),
        encoding="utf-8",
    )
    return path


def run(*args: str) -> subprocess.CompletedProcess[str]:
    """Runs the replay script with the current interpreter."""
    return subprocess.run(
        [sys.executable, str(SCRIPT), *args],
        capture_output=True,
        text=True,
        encoding="utf-8",
    )


def test_timeline(path: Path) -> None:
    """Text mode shows the role, the text, the call, and the result."""
    proc = run(str(path))
    check("timeline exits 0", proc.returncode == 0, proc.stderr[-400:])
    check("step heading names the role", "## step 1 · assistant" in proc.stdout, proc.stdout[:300])
    check("assistant text is shown", "list the deliverable folder" in proc.stdout)
    check("tool call is shown", "- call bash" in proc.stdout and "ls out" in proc.stdout)
    check("tool result is shown", "report.md" in proc.stdout)
    check(
        "malformed step does not raise",
        "(unreadable step 4)" in proc.stdout and "Traceback" not in proc.stderr,
        proc.stderr[-400:],
    )


def test_clipping(path: Path) -> None:
    """Default mode cuts a long text; --full keeps it."""
    short = run(str(path))
    long_run = run(str(path), "--full")
    check("long text is clipped", "(truncated)" in short.stdout)
    check("clipped run names the cut", "characters cut" in short.stdout)
    check("--full keeps every character", LONG_TEXT.strip() in long_run.stdout)
    check("--full prints no cut note", "characters cut" not in long_run.stdout)
    small = run(str(path), "--limit", "40")
    check("--limit sets the text cap", "40 characters cut" in small.stdout or "(truncated)" in small.stdout)


def test_json(path: Path) -> None:
    """The summary object names the counts and the file."""
    proc = run(str(path), "--json")
    check("json exits 0", proc.returncode == 0, proc.stderr[-400:])
    try:
        report = json.loads(proc.stdout)
    except ValueError as exc:
        check("json parses", False, str(exc))
        return
    check("json parses", isinstance(report, dict), proc.stdout[:200])
    if not isinstance(report, dict):
        return
    check("json counts steps", report.get("steps") == 4, str(report))
    check("json counts one call", report.get("tools", {}).get("bash") == 1, str(report))
    check("json counts the assistant turns", report.get("roles", {}).get("assistant") == 2, str(report))
    check("json names the file", str(path) in str(report.get("path")), str(report))
    check(
        "json counts clipped characters",
        isinstance(report.get("clipped_characters"), int) and report["clipped_characters"] > 0,
        str(report),
    )


def test_errors(base: Path, path: Path) -> None:
    """A missing file and an empty file exit 1; a bad limit exits 2."""
    missing = run(str(base / "absent.json"))
    check("missing file exits 1", missing.returncode == 1, str(missing.returncode))
    check("missing file names the cause", "cannot read" in missing.stderr, missing.stderr[-300:])
    empty = base / "empty.json"
    empty.write_text(json.dumps({"steps": []}), encoding="utf-8")
    blank = run(str(empty))
    check("no steps exits 1", blank.returncode == 1, str(blank.returncode))
    check("no steps names the cause", "no steps" in blank.stderr, blank.stderr[-300:])
    usage = run(str(path), "--limit", "0")
    check("bad limit exits 2", usage.returncode == 2, str(usage.returncode))


def test_schema_drift(base: Path) -> None:
    """OpenAI-style calls, block content, and dict arguments all read."""
    path = base / "drift.json"
    path.write_text(
        json.dumps(
            {
                "trajectory": [
                    {
                        "role": "assistant",
                        "content": [{"type": "text", "text": "Checking the workbook."}],
                        "tool_calls": [
                            {"name": "make_file", "arguments": {"path": "out/a.xlsx"}}
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    proc = run(str(path))
    check("nested step list is found", proc.returncode == 0, proc.stderr[-300:])
    check("block content is joined", "Checking the workbook." in proc.stdout)
    check("dict arguments are printed", "make_file" in proc.stdout and "out/a.xlsx" in proc.stdout)


def main() -> int:
    """Runs every check in a temporary folder."""
    with tempfile.TemporaryDirectory(prefix="keystone-replay-") as tmp:
        base = Path(tmp)
        path = fixture(base)
        test_timeline(path)
        test_clipping(path)
        test_json(path)
        test_errors(base, path)
        test_schema_drift(base)
    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed: {FAILURES}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
