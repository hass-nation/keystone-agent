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
ZIP   {"members": [{"path": "submission/readme.txt", "text": "..."},
                   {"path": "data.bin", "b64": "..."}]}

`patch()` copies a template workbook or memo and applies field edits, so the
sheet names, styles, formulas, and headings of the template survive.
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


def build_zip(spec: dict[str, Any]) -> bytes:
    """Builds a zip from text or base64 members, with fixed timestamps.

    Spec: {"members": [{"path": "submission/a.csv", "text": "..."} |
    {"path": "b.bin", "b64": "..."}]}. A member is text or base64, never
    both. Paths are relative and cannot point outside the archive, because a
    grader opens the archive and a traversal path is refused there. A
    `source` key is resolved by the caller (tools._zip_spec), never here.
    """
    import base64
    import binascii
    import zipfile

    members = spec.get("members")
    if not isinstance(members, list) or not members:
        raise ValueError("a zip needs a non-empty members list")
    seen: set[str] = set()
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for member in members:
            if not isinstance(member, dict):
                raise ValueError("each zip member must be an object")
            name = str(member.get("path") or "").strip()
            raw = name.replace("\\", "/").split("/")
            parts = [part for part in raw if part and part != "."]
            if (
                not parts
                or name.startswith("/")
                or name.endswith("/")
                or ".." in raw
                or ":" in parts[0]
            ):
                raise ValueError(
                    f"zip member path {name!r} must name a file inside the archive"
                )
            if "source" in member:
                raise ValueError(
                    f"zip member {name!r}: source is resolved by make_file, "
                    "not build_zip"
                )
            clean = "/".join(parts)
            if clean in seen:
                raise ValueError(f"zip member path {clean!r} appears twice")
            seen.add(clean)
            has_text = "text" in member
            has_b64 = "b64" in member
            if has_text == has_b64:
                raise ValueError(
                    f"zip member {clean!r} needs exactly one of text or b64"
                )
            if has_text:
                data = str(member["text"]).encode("utf-8")
            else:
                try:
                    data = base64.b64decode(str(member["b64"]), validate=True)
                except (binascii.Error, ValueError) as exc:
                    raise ValueError(
                        f"zip member {clean!r} is not valid base64: {exc}"
                    ) from exc
            info = zipfile.ZipInfo(clean, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, data)
        comment = str(spec.get("comment") or "").strip()
        if comment:
            archive.comment = comment.encode("utf-8")[:60000]
    return out.getvalue()


BUILDERS = {
    "xlsx": build_xlsx,
    "docx": build_docx,
    "pdf": build_pdf,
    "zip": build_zip,
}


def build(fmt: str, spec: dict[str, Any]) -> bytes:
    """Dispatches on format and returns the file bytes."""
    builder = BUILDERS.get(fmt.lower())
    if builder is None:
        raise ValueError(f"unsupported format {fmt}; use xlsx, docx, pdf, or zip")
    if not isinstance(spec, dict):
        raise ValueError("spec must be a JSON object")
    return builder(spec)


PATCH_KEYS = ("cells", "sheet_names", "append_rows", "replace")


def patch(name: str, source: bytes, edits: dict[str, Any]) -> bytes:
    """Copies a template file and applies edits, keeping its formatting.

    XLSX: `cells` sets values and keeps each cell style, `sheet_names` renames,
    `append_rows` adds rows after the last non-empty one, and `replace` rewrites
    cell strings. DOCX: `replace` rewrites paragraph and table-cell text.
    """
    if not isinstance(edits, dict):
        raise ValueError("edits must be a JSON object")
    unknown = sorted(set(edits) - set(PATCH_KEYS))
    if unknown:
        raise ValueError(
            "unknown edit key(s): "
            + ", ".join(unknown)
            + "; use "
            + ", ".join(PATCH_KEYS)
        )
    lowered = name.lower()
    if lowered.endswith(".xlsx"):
        return _patch_xlsx(source, edits)
    if lowered.endswith(".docx"):
        return _patch_docx(source, edits)
    raise ValueError(f"patch supports .xlsx and .docx templates, not {name}")


def _sheet(book: Any, name: str) -> Any:
    """Returns a worksheet by name, or raises an error that names the sheet."""
    if not name:
        raise ValueError("a sheet edit needs a sheet name")
    if name not in book.sheetnames:
        raise ValueError(
            f"template has no sheet named {name!r}; it has: "
            + ", ".join(book.sheetnames)
        )
    return book[name]


def _last_row(ws: Any) -> int:
    """Returns the number of the last row that holds a value."""
    last = 0
    for row in ws.iter_rows():
        if any(cell.value not in (None, "") for cell in row):
            last = row[0].row
    return last


def _patch_xlsx(source: bytes, edits: dict[str, Any]) -> bytes:
    """Applies the edits to a workbook and returns the new bytes."""
    from openpyxl import load_workbook

    try:
        book = load_workbook(io.BytesIO(source))
    except Exception as exc:  # noqa: BLE001 - any parser error means a bad file
        raise ValueError(f"not a readable xlsx template: {exc}") from exc

    for item in edits.get("cells") or []:
        if not isinstance(item, dict):
            raise ValueError("each cells edit must be an object")
        cell = str(item.get("cell") or "").strip().upper()
        if not cell:
            raise ValueError("a cells edit needs a cell such as B4")
        ws = _sheet(book, str(item.get("sheet") or ""))
        # Setting the value only keeps the cell's style, number format included.
        ws[cell].value = item.get("value")

    for item in edits.get("sheet_names") or []:
        if not isinstance(item, dict):
            raise ValueError("each sheet_names edit must be an object")
        old = str(item.get("from") or "")
        new = str(item.get("to") or "")
        if not new:
            raise ValueError("a sheet_names edit needs a new name")
        if len(new) > 31:
            raise ValueError(f"sheet name {new!r} is longer than 31 characters")
        if new in book.sheetnames and new != old:
            raise ValueError(f"template already has a sheet named {new!r}")
        _sheet(book, old).title = new

    for item in edits.get("append_rows") or []:
        if not isinstance(item, dict):
            raise ValueError("each append_rows edit must be an object")
        ws = _sheet(book, str(item.get("sheet") or ""))
        start = _last_row(ws) + 1
        for offset, row in enumerate(item.get("rows") or []):
            if not isinstance(row, list):
                raise ValueError("append_rows rows must be lists of values")
            for column, value in enumerate(row, start=1):
                ws.cell(row=start + offset, column=column, value=value)

    for item in edits.get("replace") or []:
        if not isinstance(item, dict):
            raise ValueError("each replace edit must be an object")
        find = str(item.get("find") or "")
        if not find:
            raise ValueError("a replace edit needs a non-empty find text")
        new_text = str(item.get("replace") or "")
        hits = 0
        for ws in book.worksheets:
            for row in ws.iter_rows():
                for cell in row:
                    value = cell.value
                    if (
                        isinstance(value, str)
                        and not value.startswith("=")
                        and find in value
                    ):
                        cell.value = value.replace(find, new_text)
                        hits += 1
        if not hits:
            raise ValueError(
                f"replace found no cell text matching {find!r}; the template "
                "does not say what the task expects"
            )

    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _replace_in_paragraph(paragraph: Any, find: str, new: str) -> int:
    """Rewrites text in a paragraph, keeping run formatting where it can."""
    hits = 0
    for run in paragraph.runs:
        if find in run.text:
            hits += run.text.count(find)
            run.text = run.text.replace(find, new)
    if hits:
        return hits
    # The text may be split across runs: rewrite it as one run, keep the first
    # run's formatting, and empty the others so nothing is duplicated.
    if find in paragraph.text:
        hits += paragraph.text.count(find)
        replaced = paragraph.text.replace(find, new)
        runs = paragraph.runs
        if runs:
            runs[0].text = replaced
            for run in runs[1:]:
                run.text = ""
        else:
            paragraph.add_run(replaced)
    return hits


def _patch_docx(source: bytes, edits: dict[str, Any]) -> bytes:
    """Rewrites memo text and returns the new bytes."""
    from docx import Document

    for key in ("cells", "sheet_names", "append_rows"):
        if edits.get(key):
            raise ValueError(f"{key} is only supported for xlsx templates")
    try:
        document = Document(io.BytesIO(source))
    except Exception as exc:  # noqa: BLE001 - any parser error means a bad file
        raise ValueError(f"not a readable docx template: {exc}") from exc

    for item in edits.get("replace") or []:
        if not isinstance(item, dict):
            raise ValueError("each replace edit must be an object")
        find = str(item.get("find") or "")
        if not find:
            raise ValueError("a replace edit needs a non-empty find text")
        new_text = str(item.get("replace") or "")
        hits = 0
        for paragraph in document.paragraphs:
            hits += _replace_in_paragraph(paragraph, find, new_text)
        for table in document.tables:
            for row in table.rows:
                for cell in row.cells:
                    for paragraph in cell.paragraphs:
                        hits += _replace_in_paragraph(paragraph, find, new_text)
        if not hits:
            raise ValueError(
                f"replace found no text matching {find!r}; the template "
                "does not say what the task expects"
            )

    out = io.BytesIO()
    document.save(out)
    return out.getvalue()
