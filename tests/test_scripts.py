"""Checks harness.run_scripts: a `.py` deliverable is run, not only compiled.

Two dev tasks hand over `solution.py`, which the grader executes. A syntax check
cannot show that the script runs and writes its outputs.

Run: .venv/bin/python tests/test_scripts.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import harness  # noqa: E402
from state import Manifest  # noqa: E402

SCRIPT = b"print('ok')\n"


class FakeSession:
    """Answers a read with a small script and reports a chosen exit code."""

    def __init__(self, code: int, output: str = "") -> None:
        self.code = code
        self.output = output
        self.commands: list[str] = []

    async def read_file(self, path: str) -> bytes:
        return SCRIPT

    async def exec(self, command: str, timeout_sec: int = 120) -> dict:
        self.commands.append(command)
        return {
            "exit_code": self.code,
            "output": self.output,
            "truncated": False,
            "timed_out": self.code == 124,
        }


def manifest_for(path: str) -> Manifest:
    """Returns a manifest whose task names `path` and whose write recorded it."""
    manifest = Manifest(f"Deliver {path}", "/app")
    manifest.record(path, len(SCRIPT))
    return manifest


async def issues(code: int, output: str = "") -> tuple[list[str], FakeSession]:
    """Runs the check and returns its issues and the session that served it."""
    session = FakeSession(code, output)
    path = "/app/files/run/output/solution.py"
    found = await harness.check_written(session, manifest_for(path))
    return found, session


def main() -> int:
    """Runs each case and prints its verdict."""
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f": {detail}"))
        if not ok:
            failures.append(name)

    found, session = asyncio.run(issues(0))
    check("a passing script reports nothing", found == [], str(found))
    check("the script runs in its own folder", "output" in session.commands[0], session.commands[0] if session.commands else "no command")
    check("the script is called by name", "solution.py" in session.commands[0])

    found, _ = asyncio.run(issues(1, "Traceback: missing output.xlsx"))
    check("a failing script is reported", len(found) == 1, str(found))
    check(
        "the report names the script and the exit code",
        found and "solution.py" in found[0] and "exit 1" in found[0],
        str(found),
    )
    check(
        "the report carries the script's output",
        found and "missing output.xlsx" in found[0],
        str(found),
    )

    found, _ = asyncio.run(issues(124))
    check(
        "a timeout is named",
        found and "timed out" in found[0],
        str(found),
    )

    found, _ = asyncio.run(issues(127, "no python interpreter on PATH"))
    check(
        "a missing interpreter is reported",
        found and "exit 127" in found[0],
        str(found),
    )

    if failures:
        print(f"{len(failures)} check(s) failed: {failures}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
