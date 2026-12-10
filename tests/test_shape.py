"""Table-driven checks for the shape classifier.

Usage: python tests/test_shape.py
Prints `ok` and exits 0 when every case passes.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from shape import Shape, classify  # noqa: E402

CASES: list[tuple[str, str, list[str], str, bool]] = [
    (
        "folder deliverable",
        "Prepare the review package in /app/files/ for the reviewer.",
        ["/app/files/"],
        "rubric",
        True,
    ),
    (
        "single zip",
        "Deliver the checked package at submission.zip.",
        ["/filesystem/job/output/submission.zip"],
        "checks",
        False,
    ),
    (
        "single script",
        "Write the routing solver to output/solution.py.",
        ["/app/files/job/output/solution.py"],
        "checks",
        False,
    ),
    (
        "single model",
        "Deliver the site model as model.ifc.",
        ["/app/files/job/submission/model.ifc"],
        "checks",
        False,
    ),
    (
        "several files",
        "Deliver solution.py and report.md.",
        ["/app/output/solution.py", "/app/output/report.md"],
        "checks",
        False,
    ),
    (
        "prose only, no path",
        "Write a memo that recommends a foundation type and explains the cost.",
        [],
        "rubric",
        True,
    ),
    ("empty task", "", [], "checks", False),
    (
        "docx file deliverable",
        "Deliver the memo as a Word file.",
        ["/filesystem/memo.docx"],
        "checks",
        False,
    ),
    (
        "folder wins over file",
        "Put memo.docx in the package folder.",
        ["/filesystem/", "/filesystem/memo.docx"],
        "rubric",
        True,
    ),
]


def _check_shape(shape: Shape, kind: str, final: bool, label: str) -> list[str]:
    problems = []
    if shape.kind != kind:
        problems.append(f"{label}: kind {shape.kind!r}, expected {kind!r}")
    if shape.final_message is not final:
        problems.append(
            f"{label}: final_message {shape.final_message}, expected {final}"
        )
    if not 1 <= len(shape.reasons) <= 3:
        problems.append(f"{label}: {len(shape.reasons)} reasons, expected 1 to 3")
    if shape.kind == "rubric" and shape.folder_paths:
        if not shape.final_message:
            problems.append(f"{label}: a folder must set final_message")
    return problems


def main() -> int:
    failures: list[str] = []
    for label, text, candidates, kind, final in CASES:
        shape = classify(text, candidates)
        failures.extend(_check_shape(shape, kind, final, label))
        if label == "several files" and len(shape.file_paths) != 2:
            failures.append(f"{label}: kept {len(shape.file_paths)} paths, expected 2")
        if label == "docx file deliverable":
            if not any("prose" in reason for reason in shape.reasons):
                failures.append(f"{label}: no prose reason in {shape.reasons}")
        if label == "folder deliverable":
            if shape.folder_paths != ("/app/files/",):
                failures.append(f"{label}: folder_paths {shape.folder_paths}")
    if failures:
        for problem in failures:
            print(f"FAIL {problem}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
