"""Checks for deliverables.inspect. Run it with the venv Python."""

from __future__ import annotations

import io
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import deliverables  # noqa: E402

FAILED: list[str] = []


def check(label: str, report, ok: bool, words: tuple[str, ...] = ()) -> None:
    """Asserts the ok flag and that a problem names the cause."""
    if report.ok != ok:
        FAILED.append(f"{label}: ok was {report.ok}, expected {ok} ({report.summary})")
        return
    if ok:
        if report.problems:
            FAILED.append(f"{label}: ok but problems={report.problems}")
        return
    if not report.problems:
        FAILED.append(f"{label}: failed with no problem text")
        return
    joined = " | ".join(report.problems).lower()
    missing = [word for word in words if word.lower() not in joined]
    if missing:
        FAILED.append(f"{label}: problems miss {missing}: {report.problems}")


def xlsx(values: list[list[object]], sheet: str = "Loads") -> bytes:
    from openpyxl import Workbook

    book = Workbook()
    worksheet = book.active
    worksheet.title = sheet
    for r, row in enumerate(values, start=1):
        for c, value in enumerate(row, start=1):
            worksheet.cell(row=r, column=c, value=value)
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def docx(body: str) -> bytes:
    from docx import Document

    document = Document()
    document.add_paragraph(body)
    document.add_table(rows=2, cols=2)
    buffer = io.BytesIO()
    document.save(buffer)
    return buffer.getvalue()


def pdf(text: str) -> bytes:
    import fitz

    document = fitz.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    data = document.tobytes()
    document.close()
    return data


def archive(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, data in members.items():
            zf.writestr(name, data)
    return buffer.getvalue()


def main() -> int:
    good_xlsx = xlsx([["Level", "kN"], ["Roof", 120], ["Total", "=B2"]])
    check("xlsx ok", deliverables.inspect("out/loads.xlsx", good_xlsx), True)
    check(
        "xlsx empty cells",
        deliverables.inspect("out/empty.xlsx", xlsx([[None, ""]])),
        False,
        ("empty",),
    )
    check(
        "xlsx not a workbook",
        deliverables.inspect("out/fake.xlsx", b"not a zip at all"),
        False,
        ("could not read",),
    )

    good_docx = docx("The roof live load is 20 psf and the total is 120 kN. " * 2)
    check("docx ok", deliverables.inspect("out/memo.docx", good_docx), True)
    # A short body beside a table is a real hand-over; an empty body is not.
    check("docx table-only body", deliverables.inspect("out/table.docx", docx("Draft")), True)
    from docx import Document

    bare = io.BytesIO()
    Document().save(bare)
    check(
        "docx empty body",
        deliverables.inspect("out/bare.docx", bare.getvalue()),
        False,
        ("under", "characters"),
    )

    good_pdf = pdf("Roof diaphragm shear check, 12.4 kip.")
    check("pdf ok", deliverables.inspect("out/report.pdf", good_pdf), True)
    check(
        "pdf not a pdf",
        deliverables.inspect("out/bad.pdf", b"%PDF-1.4 nope"),
        False,
        (),
    )

    good_zip = archive({"out/loads.csv": b"a,b\n1,2\n", "out/notes.md": b"x" * 80})
    report = deliverables.inspect("submission.zip", good_zip)
    check("zip ok", report, True)
    check(
        "zip unsafe path",
        deliverables.inspect("submission.zip", archive({"../evil.txt": b"x"})),
        False,
        ("unsafe",),
    )
    check(
        "zip folders only",
        deliverables.inspect("submission.zip", archive({"out/": b""})),
        False,
        ("folders only",),
    )
    check(
        "zip corrupt",
        deliverables.inspect("submission.zip", b"PK\x03\x04broken"),
        False,
        ("could not read",),
    )

    check("py ok", deliverables.inspect("solution.py", b"print(1)\n"), True)
    check(
        "py syntax",
        deliverables.inspect("solution.py", b"def f(:\n    pass\n"),
        False,
        ("syntax",),
    )

    good_ifc = (
        b"ISO-10303-21;\nHEADER;\nENDSEC;\nDATA;\n#1=IFCPROJECT('0',$,$,$,$,$,$,$,$);\n"
        b"ENDSEC;\nEND-ISO-10303-21;\n"
    )
    check("ifc ok", deliverables.inspect("model.ifc", good_ifc), True)
    check(
        "ifc bad footer",
        deliverables.inspect("model.ifc", b"ISO-10303-21;\n#1=IFCPROJECT('0');\n"),
        False,
        ("end-iso",),
    )
    check(
        "ifc no project",
        deliverables.inspect(
            "model.ifc", b"ISO-10303-21;\nENDSEC;\nEND-ISO-10303-21;\n"
        ),
        False,
        ("ifcproject",),
    )

    check("json ok", deliverables.inspect("out.json", b'{"a": [1, 2]}'), True)
    check(
        "json broken",
        deliverables.inspect("out.json", b"{a: 1}"),
        False,
        ("could not read",),
    )
    check(
        "jsonl ok",
        deliverables.inspect("out.jsonl", b'{"a": 1}\n{"a": 2}\n'),
        True,
    )
    check(
        "jsonl broken",
        deliverables.inspect("out.jsonl", b'{"a": 1}\nnot json\n'),
        False,
        ("could not read",),
    )
    check("csv ok", deliverables.inspect("out.csv", b"a,b\n1,2\n"), True)
    check(
        "csv one row",
        deliverables.inspect("out.csv", b"a,b\n"),
        False,
        ("two rows",),
    )
    check("md ok", deliverables.inspect("notes.md", b"x" * 60), True)
    check("md short is fine", deliverables.inspect("notes.md", b"todo"), True)
    check(
        "md blank",
        deliverables.inspect("notes.md", b"  \n "),
        False,
        ("empty",),
    )
    check(
        "empty file",
        deliverables.inspect("out/anything.bin", b""),
        False,
        ("empty",),
    )
    check(
        "unknown extension",
        deliverables.inspect("out/thing.step", b"ISO-10303-21;"),
        True,
    )

    if FAILED:
        for line in FAILED:
            print(f"FAIL {line}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
