"""Builds Office and PDF deliverables in the harness container.

The task container may have no openpyxl, python-docx, or PDF writer. When the
task asks for a workbook, memo, or PDF, the harness builds valid bytes here and
writes them over the protocol, so the format never depends on the task image.

Specs are plain JSON so a model can produce them without a schema library:

XLSX  {"sheets": [{"name": "Loads", "rows": [["Level", "kN"], ["Roof", 120]]}]}
DOCX  {"title": "...", "blocks": [{"type": "heading", "text": "...", "level": 1},
        {"type": "paragraph", "text": "..."}, {"type": "bullets", "items": [...]},
        {"type": "table", "rows": [[...]], "header": true}, {"type": "pagebreak"}]}
PDF   the same block shape as DOCX.
"""

from __future__ import annotations

import io
from typing import Any

PAGE_WIDTH, PAGE_HEIGHT, MARGIN = 595, 842, 54


def _rows(block: dict[str, Any]) -> list[list[Any]]:
    rows = block.get("rows") or []
    if not isinstance(rows, list):
        raise ValueError("table rows must be a list of lists")
    width = max((len(r) for r in rows if isinstance(r, list)), default=0)
    return [
        [cell for cell in (row if isinstance(row, list) else [row])] + [""] * (width - len(row))
        for row in rows
    ]


def build_xlsx(spec: dict[str, Any]) -> bytes:
    """Builds a workbook from a spec; strings starting with '=' become formulas."""
    from openpyxl import Workbook
    from openpyxl.styles import Font
    from openpyxl.utils import get_column_letter

    sheets = spec.get("sheets") or []
    if not isinstance(sheets, list) or not sheets:
        raise ValueError("xlsx spec needs a non-empty 'sheets' list")
    book = Workbook()
    book.remove(book.active)
    for sheet in sheets:
        if not isinstance(sheet, dict):
            raise ValueError("each sheet must be an object")
        ws = book.create_sheet(title=str(sheet.get("name") or "Sheet")[:31])
        rows = sheet.get("rows") or []
        for row in rows:
            if not isinstance(row, list):
                row = [row]
            values = []
            for cell in row:
                if isinstance(cell, str) and cell.startswith("="):
                    values.append(cell)  # a formula, kept as written
                elif isinstance(cell, (int, float, bool)) or cell is None:
                    values.append(cell)
                else:
                    values.append(str(cell))
            ws.append(values)
        if sheet.get("header", True) and ws.max_row:
            for cell in ws[1]:
                cell.font = Font(bold=True)
        for column in range(1, (ws.max_column or 1) + 1):
            longest = 8
            for row in ws.iter_rows(min_col=column, max_col=column, values_only=True):
                longest = max(longest, min(42, len(str(row[0])) if row and row[0] is not None else 0))
            ws.column_dimensions[get_column_letter(column)].width = longest + 2
        if sheet.get("freeze", True):
            ws.freeze_panes = "A2"
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def build_docx(spec: dict[str, Any]) -> bytes:
    """Builds a Word document from a block list."""
    from docx import Document

    document = Document()
    if spec.get("title"):
        document.add_heading(str(spec["title"]), level=0)
    for block in spec.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type") or "paragraph"
        if kind == "heading":
            document.add_heading(str(block.get("text") or ""), level=int(block.get("level") or 1))
        elif kind == "paragraph":
            document.add_paragraph(str(block.get("text") or ""))
        elif kind == "bullets":
            for item in block.get("items") or []:
                document.add_paragraph(str(item), style="List Bullet")
        elif kind == "table":
            rows = _rows(block)
            if rows:
                table = document.add_table(rows=len(rows), cols=len(rows[0]))
                table.style = "Table Grid"
                for r, row in enumerate(rows):
                    for c, value in enumerate(row):
                        table.cell(r, c).text = "" if value is None else str(value)
                if block.get("header", True) and len(rows) > 1:
                    for cell in table.rows[0].cells:
                        for paragraph in cell.paragraphs:
                            for run in paragraph.runs:
                                run.bold = True
        elif kind == "pagebreak":
            document.add_page_break()
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def _safe(text: str) -> str:
    """Keeps text inside the base-14 fonts' character set."""
    return text.encode("cp1252", "replace").decode("cp1252")


def _wrap(text: str, width: float, size: float, font: str) -> list[str]:
    import fitz

    lines: list[str] = []
    current = ""
    for word in _safe(text).split():
        trial = (current + " " + word).strip()
        if not current or fitz.get_text_length(trial, fontname=font, fontsize=size) <= width:
            current = trial
        else:
            lines.append(current)
            current = word
    lines.append(current)
    return lines or [""]


class _Page:
    """Just enough PDF layout for a report: headings, text, bullets, tables."""

    def __init__(self) -> None:
        import fitz

        self.fitz = fitz
        self.doc = fitz.open()
        self.page = self.doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
        self.y = MARGIN

    def _space(self, height: float) -> None:
        if self.y + height > PAGE_HEIGHT - MARGIN:
            self.page = self.doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
            self.y = MARGIN

    def line(self, text: str, size: float = 10, font: str = "helv") -> None:
        for piece in _wrap(text, PAGE_WIDTH - 2 * MARGIN, size, font):
            self._space(size + 3)
            self.page.insert_text(
                (MARGIN, self.y + size), piece, fontsize=size, fontname=font
            )
            self.y += size + 3

    def gap(self, height: float = 8) -> None:
        self.y += height

    def table(self, rows: list[list[Any]], header: bool = True) -> None:
        if not rows:
            return
        columns = max(len(row) for row in rows)
        width = (PAGE_WIDTH - 2 * MARGIN) / columns
        size = 8.0
        for index, row in enumerate(rows):
            cell_lines = [
                _wrap("" if cell is None else str(cell), width - 8, size, "cour")
                for cell in (list(row) + [""] * (columns - len(row)))
            ]
            height = max(len(lines) for lines in cell_lines) * 10 + 8
            self._space(height)
            top = self.y
            self.page.draw_rect(
                self.fitz.Rect(MARGIN, top, PAGE_WIDTH - MARGIN, top + height),
                color=(0.55, 0.55, 0.55),
                width=0.5,
            )
            for column in range(1, columns):
                x = MARGIN + column * width
                self.page.draw_line(
                    self.fitz.Point(x, top),
                    self.fitz.Point(x, top + height),
                    color=(0.55, 0.55, 0.55),
                    width=0.5,
                )
            for column, lines in enumerate(cell_lines):
                font = "cobo" if header and index == 0 else "cour"
                for number, piece in enumerate(lines):
                    self.page.insert_text(
                        (
                            MARGIN + column * width + 4,
                            top + 11 + number * 10,
                        ),
                        piece,
                        fontsize=size,
                        fontname=font,
                    )
            self.y = top + height

    def bytes(self) -> bytes:
        out = self.doc.tobytes()
        self.doc.close()
        return out


def build_pdf(spec: dict[str, Any]) -> bytes:
    """Builds a PDF report from the same block list as DOCX."""
    page = _Page()
    if spec.get("title"):
        page.line(str(spec["title"]), size=16, font="hebo")
        page.gap(6)
    for block in spec.get("blocks") or []:
        if not isinstance(block, dict):
            continue
        kind = block.get("type") or "paragraph"
        if kind == "heading":
            page.gap(4)
            size = 14 if int(block.get("level") or 1) == 1 else 12
            page.line(str(block.get("text") or ""), size=size, font="hebo")
            page.gap(2)
        elif kind == "paragraph":
            page.line(str(block.get("text") or ""))
            page.gap(4)
        elif kind == "bullets":
            for item in block.get("items") or []:
                page.line("- " + str(item))
        elif kind == "table":
            page.table(_rows(block), bool(block.get("header", True)))
            page.gap(6)
        elif kind == "pagebreak":
            page.page = page.doc.new_page(width=PAGE_WIDTH, height=PAGE_HEIGHT)
            page.y = MARGIN
    return page.bytes()


BUILDERS = {"xlsx": build_xlsx, "docx": build_docx, "pdf": build_pdf}


def build(fmt: str, spec: dict[str, Any]) -> bytes:
    """Dispatches on format and returns the file bytes."""
    builder = BUILDERS.get(fmt.lower())
    if builder is None:
        raise ValueError(f"unsupported format {fmt}; use xlsx, docx, or pdf")
    if not isinstance(spec, dict):
        raise ValueError("spec must be a JSON object")
    return builder(spec)
