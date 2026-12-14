"""Checks that `docs/CHECKLIST.md` stays true.

Reads the requirements table and asserts that each row has four cells and a
known status, that every backticked path exists, that every backticked
environment variable is read by the code, and that the tuning split still holds
18 and 11 tasks.

Usage: python tests/test_checklist.py
Prints `ok` and exits 0 when every case passes.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CHECKLIST = ROOT / "docs" / "CHECKLIST.md"
SPLIT = ROOT / "docs" / "DEV_SPLIT.md"
STATUSES = {"done", "blocked", "pending"}
REQUIRED = (
    "scripts/fair_play.py",
    "docs/DEV_SPLIT.md",
    "docs/WRITEUP.md",
    ".github/workflows/checks.yml",
)
# A token with one of these prefixes is a command or a URL, not a path.
SKIP_START = ("python3 ", "python ", "bash ", "uv ", "http://", "https://")
TICKED = re.compile(r"`([^`]+)`")
ENV_NAME = re.compile(r"^[A-Z][A-Z0-9]*_[A-Z0-9_]+$")
PATH_EXT = re.compile(r"\.[A-Za-z0-9]{1,6}$")
# Produced by the kit into artifacts/, so it is absent until the dev run.
SKIP_NAMES = {"manifest.json"}
CODE = "\n".join(
    path.read_text(encoding="utf-8")
    for path in (ROOT / "agent_config.py", ROOT / "scripts" / "preflight.py")
)


def table_rows(text: str) -> list[list[str]]:
    """Returns the data rows of every Markdown table in `text`."""
    rows: list[list[str]] = []
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("|") or set(line) <= set("|-: "):
            continue
        cells = [cell.strip() for cell in line.strip("|").split("|")]
        if cells and cells[0].lower() in ("requirement", "task"):
            continue
        rows.append(cells)
    return rows


def task_rows(section: str) -> int:
    """Counts the task rows of one table: each starts with a backticked id."""
    return sum(1 for line in section.splitlines() if line.startswith("| `"))


def main() -> int:
    failures: list[str] = []
    text = CHECKLIST.read_text(encoding="utf-8")
    rows = table_rows(text)

    if len(rows) < 11:
        failures.append(f"checklist has {len(rows)} rows, expected at least 11")
    for index, cells in enumerate(rows, 1):
        if len(cells) != 4:
            failures.append(f"row {index} has {len(cells)} cells, expected 4")
            continue
        if cells[3] not in STATUSES:
            failures.append(f"row {index} status {cells[3]!r} is not one of {sorted(STATUSES)}")

    for name in REQUIRED:
        if name not in text:
            failures.append(f"checklist does not name {name}")

    cells = " ".join(cell for row in rows for cell in row)
    for token in TICKED.findall(cells):
        if " " in token or "*" in token or "<" in token or token.endswith("/"):
            continue
        if token.startswith(SKIP_START) or token.startswith("-"):
            continue
        if token in SKIP_NAMES:
            continue
        if ENV_NAME.match(token):
            if token not in CODE:
                failures.append(f"env var {token} is not read by the harness code")
            continue
        if token == "LICENSE" or "/" in token or PATH_EXT.search(token):
            if not (ROOT / token).exists():
                failures.append(f"path {token} does not exist")

    licence = (ROOT / "LICENSE").read_text(encoding="utf-8")[:2000]
    if "Apache License" not in licence and "MIT License" not in licence:
        failures.append("LICENSE is neither Apache-2.0 nor MIT")

    split = SPLIT.read_text(encoding="utf-8")
    tuning = split.split("## Tuning set", 1)[-1].split("## Held-out set", 1)[0]
    held = split.split("## Held-out set", 1)[-1].split("## Commands", 1)[0]
    if task_rows(tuning) != 18:
        failures.append(f"tuning set has {task_rows(tuning)} tasks, expected 18")
    if task_rows(held) != 11:
        failures.append(f"held-out set has {task_rows(held)} tasks, expected 11")

    if failures:
        for problem in failures:
            print(f"FAIL {problem}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
