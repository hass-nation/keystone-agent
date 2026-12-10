"""Checks docs_build.build_zip: a valid archive, safe member paths, clear errors.

The dev set's checks tasks hand over `submission.zip`, so the harness must be
able to build a valid one without a zip tool in the task image.

Run: .venv/bin/python tests/test_zip.py
"""

from __future__ import annotations

import asyncio
import base64
import io
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import deliverables  # noqa: E402
import docs_extract  # noqa: E402
from agent_config import Config  # noqa: E402
from docs_build import build, build_zip  # noqa: E402
from state import Manifest  # noqa: E402
from tools import Toolbox  # noqa: E402

SHEET = b"PK\x03\x04fake workbook bytes"


def refusals(spec: dict) -> str:
    """Returns the error text from build_zip, or '' when it did not refuse."""
    try:
        build_zip(spec)
    except ValueError as exc:
        return str(exc)
    return ""


def main() -> int:
    """Runs the cases and prints each verdict."""
    failures: list[str] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        print(("PASS  " if ok else "FAIL  ") + name + ("" if ok else f": {detail}"))
        if not ok:
            failures.append(name)

    payload = base64.b64encode(b"\x00\x01binary").decode("ascii")
    spec = {
        "comment": "dev",
        "members": [
            {"path": "submission/README.txt", "text": "hello"},
            {"path": "submission/data.bin", "b64": payload},
            {"path": "./submission/./notes.md", "text": "# notes\n"},
        ],
    }
    data = build("zip", spec)
    check("build dispatches on zip", data[:2] == b"PK", data[:8])
    check("build is deterministic", build_zip(spec) == data)

    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        names = archive.namelist()
        check(
            "member paths are kept and cleaned",
            names
            == ["submission/README.txt", "submission/data.bin", "submission/notes.md"],
            str(names),
        )
        check(
            "text round-trips",
            archive.read("submission/README.txt") == b"hello",
            str(archive.read("submission/README.txt")),
        )
        check(
            "base64 round-trips",
            archive.read("submission/data.bin") == b"\x00\x01binary",
        )
        check("the comment is kept", archive.comment == b"dev", str(archive.comment))
        check("the archive has no testzip errors", archive.testzip() is None)

    report = deliverables.inspect("submission.zip", data)
    check("check_deliverable accepts it", report.ok, report.summary)

    refusals_cases = {
        "an absolute path": [{"path": "/etc/passwd", "text": "x"}],
        "a parent path": [{"path": "a/../../b.txt", "text": "x"}],
        "a duplicate path": [
            {"path": "a.txt", "text": "x"},
            {"path": "a.txt", "text": "y"},
        ],
        "text and b64 together": [{"path": "a.txt", "text": "x", "b64": payload}],
        "neither text nor b64": [{"path": "a.txt"}],
        "bad base64": [{"path": "a.bin", "b64": "not base64!"}],
    }
    for label, members in refusals_cases.items():
        message = refusals({"members": members})
        check(f"refuses {label}", bool(message), "accepted it")
    check("refuses no members", bool(refusals({"members": []})))

    class FakeSession:
        """Answers a read with SHEET and keeps what a tool writes."""

        def __init__(self) -> None:
            self.written: dict[str, bytes] = {}

        async def read_file(self, path: str) -> bytes:
            return SHEET

        async def write_file(self, path: str, data, append: bool = False) -> int:
            self.written[path] = bytes(data)
            return len(data)

    session = FakeSession()
    cfg = Config(
        model="test",
        effort=None,
        max_output_tokens=1000,
        context_tokens=1000,
        result_chars=1000,
        vision=False,
        verify_rounds=0,
    )
    box = Toolbox(session, Manifest("task", "/app"), cfg)
    made = asyncio.run(
        box.call(
            "make_file",
            {
                "path": "/app/out/submission.zip",
                "format": "zip",
                "spec": {
                    "members": [
                        {"path": "submission/calc.xlsx", "source": "/app/out/calc.xlsx"},
                    ]
                },
            },
        )
    )
    check("make_file builds a zip from a source file", "wrote" in made.text, made.text)
    packed = session.written.get("/app/out/submission.zip", b"")
    with zipfile.ZipFile(io.BytesIO(packed)) as archive:
        check(
            "the source file's bytes are in the archive",
            archive.read("submission/calc.xlsx") == SHEET,
        )

    package = build_zip(
        {
            "members": [
                {"path": "readme.txt", "text": "Hello package"},
                {
                    "path": "memo.docx",
                    "b64": base64.b64encode(
                        build("docx", {"title": "Package memo", "blocks": []})
                    ).decode("ascii"),
                },
            ]
        }
    )
    view = docs_extract.summarize("package.zip", package)
    check("extract lists the members", "readme.txt" in view, view[:200])
    check("extract reads a text member", "Hello package" in view, view[:400])
    check("extract parses a docx member", "Package memo" in view, view[:600])

    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w") as archive:
        archive.writestr("../escape.txt", "x")
        archive.writestr("ok.txt", "fine")
    unsafe = docs_extract.summarize("bad.zip", bomb.getvalue())
    check("extract flags an unsafe member", "Unsafe member" in unsafe, unsafe[:200])

    refused = asyncio.run(
        box.call(
            "make_file",
            {
                "path": "/app/out/bad.zip",
                "format": "zip",
                "spec": {
                    "members": [
                        {"path": "a.txt", "text": "x", "source": "/app/a.txt"},
                    ]
                },
            },
        )
    )
    check("a member with source and text is refused", "error" in refused.text, refused.text)

    if failures:
        print(f"{len(failures)} check(s) failed: {failures}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
