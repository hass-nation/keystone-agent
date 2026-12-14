#!/usr/bin/env python3
"""Fair-play linter for the files this competition entry ships.

The organizers audit top entries. This script checks the commit for the things
that get an entry disqualified: a dev-set task id, a hard-coded answer, a
hard-coded network host, a wrong model name, a licence other than Apache-2.0 or
MIT, a file that does not compile, and code that reads or writes `artifacts/`.

    python scripts/fair_play.py
    python scripts/fair_play.py --json
    python scripts/fair_play.py path/to/repo        # a fixture in a test

Exit 0 when the commit is clean, 1 when there are findings, and 2 on a usage
error.

The URL rule is deliberately narrow. A `http://` or `https://` literal with no
host after it is a scheme string, not a host. A loopback host (127.0.0.1,
localhost, 0.0.0.0, ::1) is the protocol's own local bridge, not a network
service. A URL after a `#` on the same line is a comment. Only a real, remote
host literal is a finding.

The answer rule is also narrow. It flags a bare number assigned to a name that
is `answer`, `expected`, or `result`, or that starts or ends with one of those
words (`EXPECTED_FLOW`, `the_answer`). A name such as `MAX_CHARS` is not
flagged.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import re
import sys
from pathlib import Path
from typing import Sequence

# The files the competition commit contains, from AGENTS.md.
SUBMISSION = (
    "submission.yaml",
    "serve.py",
    "harness.py",
    "agent.py",
    "agent_config.py",
    "tools.py",
    "deliverables.py",
    "docs_build.py",
    "docs_extract.py",
    "prompts.py",
    "shape.py",
    "state.py",
    "taskbridge.py",
    "requirements.txt",
    "LICENSE",
)

# A host that stays on this machine is not a network service.
LOOPBACK = {"127.0.0.1", "localhost", "0.0.0.0", "::1", "[::1]"}
LICENSES = ("Apache License", "MIT License")
ANSWER_WORDS = ("answer", "expected", "result")

# A dev task row in docs/DEV_SPLIT.md: | `task-id` | Domain | ...
TASK_ID_ROW = re.compile(r"^\|\s*`([a-z0-9][a-z0-9-]*)`\s*\|")
URL_RE = re.compile(r"https?://(\[[0-9A-Fa-f:]+\]|[A-Za-z0-9_.*-]+)")
ARTIFACT_RE = re.compile(r"""["'][^"'\n]*artifacts/""")
MODEL_API_RE = re.compile(r"^\s*model_api:\s*(\S+)\s*(?:#.*)?$")
GCP_MODEL_RE = re.compile(r"^google-cloud/[A-Za-z0-9][A-Za-z0-9._:-]*$")
# A bare number assigned to a name that sounds like an answer.
ASSIGN_RE = re.compile(
    r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*"
    r"(?::\s*[A-Za-z_][\w\[\]|., ]*)?=\s*(-?\d[\d_]*(?:\.\d+)?)\s*$"
)


@dataclasses.dataclass(frozen=True)
class Finding:
    """One fair-play problem, at one line of one submission file."""

    rule: str
    path: str
    line: int
    message: str

    def text(self) -> str:
        """Formats the finding as `path:line: message`."""
        return f"{self.path}:{self.line}: {self.message}"

    def as_dict(self) -> dict[str, object]:
        """Returns the finding as plain data, for `--json`."""
        return dataclasses.asdict(self)


def _line_at(text: str, index: int) -> int:
    """Returns the 1-based line number of a character index."""
    return text.count("\n", 0, max(0, index)) + 1


def dev_task_ids(root: Path) -> list[str]:
    """Reads the dev-set task ids from `docs/DEV_SPLIT.md` tables."""
    try:
        text = (root / "docs" / "DEV_SPLIT.md").read_text(encoding="utf-8")
    except OSError:
        return []
    ids: list[str] = []
    for line in text.splitlines():
        match = TASK_ID_ROW.match(line)
        if match and match.group(1) not in ids:
            ids.append(match.group(1))
    return ids


def _answer_name(name: str) -> bool:
    """True when a variable name claims to hold an answer, expected value, or result."""
    lowered = name.lower()
    return any(
        lowered == word
        or lowered.startswith(word + "_")
        or lowered.endswith("_" + word)
        for word in ANSWER_WORDS
    )


def _task_findings(text: str, path: str, task_ids: Sequence[str]) -> list[Finding]:
    """Flags a dev task id in a submission file."""
    for task_id in task_ids:
        index = text.find(task_id)
        if index >= 0:
            return [
                Finding(
                    "task-id",
                    path,
                    _line_at(text, index),
                    f"the dev task id {task_id!r} appears in a submission file",
                )
            ]
    return []


def _artifact_findings(text: str, path: str) -> list[Finding]:
    """Flags a quoted `artifacts/` path, which the harness must never touch."""
    return [
        Finding(
            "artifacts",
            path,
            _line_at(text, match.start()),
            "the harness must not read or write `artifacts/`; "
            "only the competition kit writes it",
        )
        for match in ARTIFACT_RE.finditer(text)
    ]


def _python_findings(text: str, path: str) -> list[Finding]:
    """Flags a hard-coded answer, a remote host, and a file that does not compile."""
    findings: list[Finding] = []
    for number, line in enumerate(text.splitlines(), 1):
        match = ASSIGN_RE.match(line)
        if match and _answer_name(match.group(1)):
            findings.append(
                Finding(
                    "answer",
                    path,
                    number,
                    f"{match.group(1)} = {match.group(2)} looks like a hard-coded "
                    "task answer; compute it from the task files instead",
                )
            )
        hash_at = line.find("#")
        for url in URL_RE.finditer(line):
            if 0 <= hash_at < url.start():
                continue
            host = url.group(1)
            if host in LOOPBACK:
                continue
            findings.append(
                Finding(
                    "host",
                    path,
                    number,
                    f"hard-coded network host {host!r}; the harness may call only "
                    "its own model endpoint",
                )
            )
    try:
        compile(text, path, "exec")
    except SyntaxError as exc:
        findings.append(
            Finding(
                "syntax",
                path,
                exc.lineno or 1,
                f"the file does not compile: {exc.msg}",
            )
        )
    return findings


def _model_findings(text: str, path: str) -> list[Finding]:
    """Flags a missing, repeated, or non-`google-cloud` model_api line."""
    values: list[tuple[int, str]] = []
    for number, line in enumerate(text.splitlines(), 1):
        match = MODEL_API_RE.match(line)
        if match:
            values.append((number, match.group(1).strip("'\"")))
    if len(values) != 1:
        return [
            Finding(
                "model",
                path,
                values[0][0] if values else 1,
                "submission.yaml must name exactly one model_api; "
                f"found {len(values)}",
            )
        ]
    number, value = values[0]
    if not GCP_MODEL_RE.match(value):
        return [
            Finding(
                "model",
                path,
                number,
                f"model_api must name one google-cloud/<id> model; found {value!r}",
            )
        ]
    return []


def _license_findings(text: str, path: str) -> list[Finding]:
    """Flags a licence that is neither Apache-2.0 nor MIT."""
    head = "\n".join(text.splitlines()[:20])
    if any(name in head for name in LICENSES):
        return []
    return [
        Finding("license", path, 1, "LICENSE must be Apache-2.0 or MIT")
    ]


def findings_for(
    text: str, path: str, task_ids: Sequence[str] = ()
) -> list[Finding]:
    """Returns every fair-play finding in one file's text.

    Args:
      text: The file contents.
      path: The file name, relative to the repository root.
      task_ids: The dev task ids to look for; empty skips that rule.

    Returns:
      The findings, in line order where the rule has a line.
    """
    findings = _task_findings(text, path, task_ids)
    findings += _artifact_findings(text, path)
    if path.endswith(".py"):
        findings += _python_findings(text, path)
    elif path == "submission.yaml":
        findings += _model_findings(text, path)
    elif path == "LICENSE":
        findings += _license_findings(text, path)
    return findings


def check_submission(root: Path) -> list[Finding]:
    """Checks every file in the submission set under `root`."""
    root = Path(root)
    task_ids = dev_task_ids(root)
    findings: list[Finding] = []
    for name in SUBMISSION:
        path = root / name
        if not path.is_file():
            findings.append(
                Finding("missing", name, 0, "a submission file is missing from this commit")
            )
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            findings.append(Finding("read", name, 0, f"cannot be read: {exc}"))
            continue
        findings += findings_for(text, name, task_ids)
    findings.sort(key=lambda finding: (finding.path, finding.line, finding.rule))
    return findings


def main(argv: Sequence[str] | None = None) -> int:
    """Runs the linter and returns a process exit status."""
    parser = argparse.ArgumentParser(
        description="Check the submission files for fair-play problems."
    )
    parser.add_argument(
        "root",
        nargs="?",
        default=str(Path(__file__).resolve().parents[1]),
        help="repository root to check (default: the repository above this script)",
    )
    parser.add_argument("--json", action="store_true", help="print findings as JSON")
    args = parser.parse_args(argv)

    root = Path(args.root)
    if not root.is_dir():
        print(f"fair play: not a folder: {root}", file=sys.stderr)
        return 2
    findings = check_submission(root)
    if args.json:
        print(
            json.dumps(
                {
                    "findings": [finding.as_dict() for finding in findings],
                    "submission": list(SUBMISSION),
                },
                indent=2,
            )
        )
    else:
        for finding in findings:
            print(finding.text())
        print(
            f"fair play: {len(findings)} finding(s)"
            if findings
            else "fair play: clean"
        )
    return 1 if findings else 0


if __name__ == "__main__":
    raise SystemExit(main())
