"""Checks scripts/wsl_inner.sh: argument order, empty flag, missing kit, exports.

The script is the WSL side of scripts/dev_run.sh on Windows. It is plain bash,
so this test runs it on Linux CI against a stub dev_run.sh, with no WSL.

Run: .venv/bin/python tests/test_wsl_inner.py    (needs bash)
"""

from __future__ import annotations

import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INNER = ROOT / "scripts" / "wsl_inner.sh"
STUB = """#!/usr/bin/env bash
printf 'ARG=[%s]\\n' "$*"
printf 'HF=[%s]\\n' "${HF_HOME:-}"
"""


def run(*args: str) -> subprocess.CompletedProcess[str]:
    """Runs the launcher with bash and returns the finished process."""
    return subprocess.run(
        ["bash", str(INNER), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def main() -> int:
    """Runs each case and prints its verdict."""
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f": {detail}"))
        if not ok:
            failures.append(name)

    with tempfile.TemporaryDirectory(prefix="wsl-inner-") as tmp:
        work = Path(tmp)
        kit = work / "kit"
        kit.mkdir()
        entry = work / "entry"
        (entry / "scripts").mkdir(parents=True)
        (entry / "scripts" / "dev_run.sh").write_text(STUB, encoding="utf-8")

        done = run(str(kit), str(entry), "", "HF_HOME=/cache/hf")
        check(
            "an empty flag runs dev_run.sh with no argument",
            done.returncode == 0 and "ARG=[]" in done.stdout,
            done.stderr or done.stdout,
        )
        check(
            "a NAME=value argument reaches the child",
            "HF=[/cache/hf]" in done.stdout,
            done.stdout,
        )

        done = run(str(kit), str(entry), "--check")
        check(
            "the flag is forwarded",
            done.returncode == 0 and "ARG=[--check]" in done.stdout,
            done.stdout,
        )

        done = run(str(work / "absent"), str(entry), "")
        check(
            "a missing kit exits 2",
            done.returncode == 2,
            done.stdout or done.stderr,
        )
        check(
            "a missing kit says how to fix it",
            "WSL_KIT" in done.stderr,
            done.stderr,
        )

    if failures:
        print(f"{len(failures)} check(s) failed: {failures}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
