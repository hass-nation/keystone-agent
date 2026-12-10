"""Checks for docs_build.patch: template edits must keep the template's format.

Run: .venv/Scripts/python.exe tests/test_patch.py
"""

from __future__ import annotations

import io
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from docs_build import patch  # noqa: E402


def template_workbook() -> bytes:
    """Builds a workbook with a bold header, a formula, and a column width."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    book = Workbook()
    inputs = book.active
    inputs.title = "Inputs"
    inputs.append(["Item", "Qty", "Note"])
    inputs.append(["Footing A", 2, "spread"])
    inputs.append(["Footing B", 3, "combined"])
    inputs["B4"] = "=SUM(B2:B3)"
    inputs["A1"].font = Font(bold=True)
    inputs.column_dimensions["A"].width = 30
    tracker = book.create_sheet("Tracker")
    tracker["A1"] = "Status"
    tracker["C1"] = "DRAFT memo"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def template_document() -> bytes:
    """Builds a memo with a heading, a two-run paragraph, and a table."""
    from docx import Document

    document = Document()
    document.add_heading("Validation memo", level=1)
    paragraph = document.add_paragraph()
    paragraph.add_run("Status: ").bold = True
    paragraph.add_run("DRAFT for review")
    table = document.add_table(rows=2, cols=2)
    table.cell(0, 0).text = "Field"
    table.cell(0, 1).text = "Value"
    table.cell(1, 0).text = "Result"
    table.cell(1, 1).text = "DRAFT"
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def test_xlsx_patch() -> None:
    """A patched workbook keeps its formula, bold header, and column width."""
    from openpyxl import load_workbook

    source = template_workbook()
    out = patch(
        "schedule.xlsx",
        source,
        {
            "cells": [{"sheet": "Tracker", "cell": "A1", "value": 12.5}],
            "sheet_names": [{"from": "Inputs", "to": "Loads"}],
            "append_rows": [{"sheet": "Tracker", "rows": [["Rev B", 7]]}],
            "replace": [{"find": "DRAFT", "replace": "Rev B"}],
        },
    )
    book = load_workbook(io.BytesIO(out))
    assert "Loads" in book.sheetnames, book.sheetnames
    assert "Inputs" not in book.sheetnames, book.sheetnames
    loads = book["Loads"]
    tracker = book["Tracker"]
    assert tracker["A1"].value == 12.5
    assert loads["B4"].value == "=SUM(B2:B3)", loads["B4"].value
    assert loads["A1"].font.bold is True, "header style was lost"
    assert loads.column_dimensions["A"].width == 30, loads.column_dimensions["A"].width
    assert tracker["A2"].value == "Rev B", tracker["A2"].value
    assert tracker["B2"].value == 7, tracker["B2"].value
    assert tracker["C1"].value == "Rev B memo", tracker["C1"].value


def test_docx_patch() -> None:
    """A patched memo keeps its heading and bold run, and changes table text."""
    from docx import Document

    source = template_document()
    out = patch("memo.docx", source, {"replace": [{"find": "DRAFT", "replace": "Rev B"}]})
    document = Document(io.BytesIO(out))
    assert document.paragraphs[0].text == "Validation memo"
    body = document.paragraphs[1]
    assert body.text == "Status: Rev B for review", body.text
    assert body.runs[0].text == "Status: " and body.runs[0].bold is True
    table = document.tables[0]
    assert table.cell(0, 0).text == "Field"
    assert table.cell(1, 1).text == "Rev B", table.cell(1, 1).text


def test_errors() -> None:
    """Every mismatch raises a ValueError that names the cause."""
    source = template_workbook()

    def raises(fn, needle: str) -> None:
        try:
            fn()
        except ValueError as exc:
            assert needle.lower() in str(exc).lower(), (needle, str(exc))
            return
        raise AssertionError(f"no ValueError for {needle!r}")

    raises(lambda: patch("report.pdf", b"", {}), "xlsx")
    raises(
        lambda: patch(
            "a.xlsx", source, {"cells": [{"sheet": "Nope", "cell": "A1", "value": 1}]}
        ),
        "Nope",
    )
    raises(lambda: patch("a.xlsx", source, {"replace": [{"find": "ZZZ"}]}), "ZZZ")
    raises(lambda: patch("a.xlsx", source, {"style": []}), "unknown edit key")
    raises(
        lambda: patch(
            "memo.docx", template_document(), {"cells": [{"sheet": "x", "cell": "A1"}]}
        ),
        "xlsx",
    )


def main() -> int:
    for test in (test_xlsx_patch, test_docx_patch, test_errors):
        test()
    print("ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
