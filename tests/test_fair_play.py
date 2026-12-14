"""Checks for scripts/fair_play.py: the rules, the fixtures, and the CLI."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import fair_play  # noqa: E402

FAILURES: list[str] = []

# A small, clean submission set. Each .py file is valid and holds no answer.
CLEAN = {
    "submission.yaml": "name: test-entry\nmodel_api: google-cloud/test-model\n",
    "serve.py": "print('serve')\n",
    "harness.py": "def solve(session):\n    return 'ok'\n",
    "agent.py": "pass\n",
    "agent_config.py": "pass\n",
    "tools.py": "pass\n",
    "deliverables.py": "pass\n",
    "docs_build.py": "pass\n",
    "docs_extract.py": "pass\n",
    "prompts.py": "pass\n",
    "shape.py": "pass\n",
    "state.py": "pass\n",
    "taskbridge.py": "pass\n",
    "requirements.txt": "openai==2.54.0\n",
    "LICENSE": "MIT License\n\nCopyright (c) 2026\n",
    "docs/DEV_SPLIT.md": "| Task | Domain |\n|---|---|\n| `fake-task-id` | Civil engineering |\n",
}


def check(name: str, condition: bool, detail: str = "") -> None:
    print(
        ("PASS  " if condition else "FAIL  ")
        + name
        + (f"  [{detail}]" if detail and not condition else "")
    )
    if not condition:
        FAILURES.append(name)


def write_repo(root: Path, overrides: dict[str, str] | None = None) -> None:
    """Writes a minimal repository, with `overrides` replacing named files."""
    files = dict(CLEAN)
    files.update(overrides or {})
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def rules(findings: list[fair_play.Finding]) -> set[str]:
    return {finding.rule for finding in findings}


def test_real_repo() -> None:
    findings = fair_play.check_submission(ROOT)
    check(
        "the real submission set is clean",
        not findings,
        "\n".join(finding.text() for finding in findings),
    )
    check(
        "the dev split ids are found",
        "data-hall-mep-routing" in fair_play.dev_task_ids(ROOT),
        str(fair_play.dev_task_ids(ROOT)[:3]),
    )


def test_rules() -> None:
    found = fair_play.findings_for("TASK = 'fake-task-id'\n", "harness.py", ["fake-task-id"])
    check("a dev task id is a finding", "task-id" in rules(found), str(found))
    found = fair_play.findings_for("ANSWER = 42\n", "harness.py")
    check("a hard-coded answer is a finding", "answer" in rules(found), str(found))
    found = fair_play.findings_for("EXPECTED_FLOW = 12.5\n", "harness.py")
    check("a hard-coded expected value is a finding", "answer" in rules(found), str(found))
    found = fair_play.findings_for("MAX_CHARS = 20000\n", "harness.py")
    check("an ordinary constant is not a finding", not found, str(found))
    found = fair_play.findings_for(
        "url = 'https://example.com/data'\n", "tools.py"
    )
    check("a hard-coded host is a finding", "host" in rules(found), str(found))
    found = fair_play.findings_for(
        "url = f'http://127.0.0.1:{port}/v1'\n", "taskbridge.py"
    )
    check("a loopback url is not a finding", not found, str(found))
    found = fair_play.findings_for("# see https://example.com\n", "agent.py")
    check("a url in a comment is not a finding", not found, str(found))
    found = fair_play.findings_for(
        "open('artifacts/out.csv', 'w')\n", "tools.py"
    )
    check("an artifacts path is a finding", "artifacts" in rules(found), str(found))
    found = fair_play.findings_for("broken(\n", "serve.py")
    check("a syntax error is a finding", "syntax" in rules(found), str(found))


def test_fake_repo() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="fair-play-"))
    try:
        write_repo(
            tmp,
            {
                "harness.py": (
                    "TASK = 'fake-task-id'\n"
                    "import urllib.request\n"
                    "urllib.request.urlopen('https://example.com/task')\n"
                ),
                "tools.py": "open('artifacts/out.csv', 'w')\n",
                "submission.yaml": "name: test\nmodel_api: openai/other\n",
                "LICENSE": "All rights reserved.\n",
            },
        )
        found = rules(fair_play.check_submission(tmp))
        for rule in ("task-id", "host", "artifacts", "model", "license"):
            check(f"the fake repo reports the {rule} rule", rule in found, str(sorted(found)))
        (tmp / "prompts.py").unlink()
        found = rules(fair_play.check_submission(tmp))
        check("a missing submission file is a finding", "missing" in found, str(sorted(found)))
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "fair_play.py"), *args],
        capture_output=True,
        text=True,
    )


def test_cli() -> None:
    clean = Path(tempfile.mkdtemp(prefix="fair-play-clean-"))
    dirty = Path(tempfile.mkdtemp(prefix="fair-play-dirty-"))
    try:
        write_repo(clean)
        write_repo(dirty, {"harness.py": "ANSWER = 42\n"})
        proc = run_cli(str(clean))
        check("clean repo exits 0", proc.returncode == 0, proc.stdout + proc.stderr)
        check("clean repo says so", "fair play: clean" in proc.stdout, proc.stdout)
        proc = run_cli(str(dirty))
        check("dirty repo exits 1", proc.returncode == 1, proc.stdout + proc.stderr)
        check("dirty repo prints a count", "1 finding(s)" in proc.stdout, proc.stdout)
        proc = run_cli(str(clean), "--json")
        try:
            data = json.loads(proc.stdout)
        except ValueError:
            data = {}
        check(
            "json mode prints findings and the file list",
            set(data) == {"findings", "submission"},
            proc.stdout[:200],
        )
        proc = run_cli(str(clean / "does-not-exist"))
        check("a missing root exits 2", proc.returncode == 2, proc.stdout + proc.stderr)
    finally:
        shutil.rmtree(clean, ignore_errors=True)
        shutil.rmtree(dirty, ignore_errors=True)


def main() -> int:
    test_real_repo()
    test_rules()
    test_fake_repo()
    test_cli()
    print()
    if FAILURES:
        print(f"{len(FAILURES)} check(s) failed: {FAILURES}")
        return 1
    print("all checks passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
