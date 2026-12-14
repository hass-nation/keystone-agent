"""Deterministic checks on deliverable bytes read over the protocol.

The verifier reads the files and judges the engineering. This module checks the
shape: a file that exists but opens as empty, holds the wrong structure, or
cannot compile is a failure the reader can miss.

`inspect` never raises. Every error becomes a problem string, so the harness can
print the result in the closing summary and feed it to a repair round.
"""

from __future__ import annotations

import csv
import dataclasses
import io
import json
import re
import zipfile

# A memo shorter than this is a placeholder, not a hand-over.
MIN_TEXT = 40
# Text extraction stops after this many pages of a PDF.
MAX_PDF_PAGES = 40
# Cells read from a workbook before the count stops.
MAX_CELLS = 20_000
# A zip larger than this is not read in full for a corruption test.
MAX_ZIP_TEST = 64 << 20


@dataclasses.dataclass(frozen=True)
class Report:
    """The result of one shape check."""

    path: str
    ok: bool
    summary: str
    problems: tuple[str, ...]


def _extension(name: str) -> str:
    base = name.replace("\\", "/").rsplit("/", 1)[-1]
    if "." not in base:
        return ""
    return base.rsplit(".", 1)[-1].strip().lower()


def _shown(items: list[str], limit: int) -> str:
    items = [item for item in items if item]
    if len(items) <= limit:
        return ", ".join(items)
    return ", ".join(items[:limit]) + f", and {len(items) - limit} more"


def _check_zip(data: bytes, limit: int) -> tuple[str, list[str]]:
    problems: list[str] = []
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        if sum(entry.file_size for entry in entries) <= MAX_ZIP_TEST:
            broken = archive.testzip()
            if broken:
                problems.append(f"a member is corrupt: {broken}")
    files = [entry for entry in entries if not entry.is_dir()]
    unsafe = [
        name
        for name in names
        if name.startswith(("/", "\\")) or ".." in name.replace("\\", "/").split("/")
    ]
    if not entries:
        problems.append("the zip has no members")
    elif not files:
        problems.append("the zip holds folders only")
    if unsafe:
        problems.append("unsafe member path: " + _shown(unsafe, limit))
    roots = sorted({name.replace("\\", "/").split("/")[0] for name in names if name})
    summary = f"zip with {len(files)} files under {_shown(roots, limit) or '(nothing)'}"
    return summary, problems


def _check_xlsx(data: bytes, limit: int) -> tuple[str, list[str]]:
    from openpyxl import load_workbook

    problems: list[str] = []
    book = load_workbook(io.BytesIO(data), read_only=True, data_only=False)
    try:
        names = list(book.sheetnames)
        filled = 0
        formulas = 0
        for sheet in book.worksheets:
            for row in sheet.iter_rows():
                for cell in row:
                    if cell.value is None or cell.value == "":
                        continue
                    filled += 1
                    if isinstance(cell.value, str) and cell.value.startswith("="):
                        formulas += 1
                    if filled >= MAX_CELLS:
                        break
                if filled >= MAX_CELLS:
                    break
            if filled >= MAX_CELLS:
                break
    finally:
        book.close()
    if not names:
        problems.append("the workbook has no sheets")
    if not filled:
        problems.append("every cell is empty")
    summary = (
        f"xlsx with {len(names)} sheets ({_shown(names, limit)}) "
        f"and {filled:,} filled cells, {formulas:,} formulas"
    )
    return summary, problems


def _docx_text(document) -> tuple[str, int]:
    lines = [paragraph.text for paragraph in document.paragraphs]
    cells = 0
    for table in document.tables:
        for row in table.rows:
            for cell in row.cells:
                cells += 1
                lines.append(cell.text)
    return "\n".join(lines).strip(), cells


def _check_docx(data: bytes, limit: int) -> tuple[str, list[str]]:
    from docx import Document

    document = Document(io.BytesIO(data))
    text, cells = _docx_text(document)
    problems: list[str] = []
    # A table-only memo has no paragraph text; the cells carry the content.
    if len(text) < MIN_TEXT and cells == 0:
        problems.append(f"the body is under {MIN_TEXT} characters and has no table cells")
    summary = (
        f"docx with {len(document.paragraphs)} paragraphs and "
        f"{len(document.tables)} tables ({cells} cells), {len(text):,} characters"
    )
    return summary, problems


def _check_pptx(data: bytes, limit: int) -> tuple[str, list[str]]:
    from pptx import Presentation

    deck = Presentation(io.BytesIO(data))
    slides = len(deck.slides)
    chars = 0
    tables = 0
    cells = 0
    for slide in deck.slides:
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False):
                chars += len(shape.text_frame.text.strip())
            if getattr(shape, "has_table", False):
                tables += 1
                for row in shape.table.rows:
                    for cell in row.cells:
                        cells += 1
                        chars += len(cell.text.strip())
    problems: list[str] = []
    if slides == 0:
        problems.append("the deck has no slides")
    elif chars < MIN_TEXT:
        problems.append(f"the deck has under {MIN_TEXT} characters of text")
    summary = (
        f"pptx with {slides} slides, {tables} tables ({cells} cells), "
        f"{chars:,} characters"
    )
    return summary, problems


def _check_pdf(data: bytes, limit: int) -> tuple[str, list[str]]:
    import fitz

    problems: list[str] = []
    document = fitz.open(stream=data, filetype="pdf")
    try:
        pages = document.page_count
        chars = 0
        images = 0
        drawings = 0
        for page in document[: min(pages, MAX_PDF_PAGES)]:
            text = page.get_text("text")
            chars += len(text)
            if text.strip():
                continue
            # A page with no text is still valid when it carries a picture or
            # vector geometry: a scan or a CAD export.
            try:
                images += len(page.get_images(full=False))
                drawings += len(page.get_drawings())
            except Exception:  # noqa: BLE001 - a reader quirk is not the finding
                pass
    finally:
        document.close()
    if pages == 0:
        problems.append("the PDF has no pages")
    elif pages <= MAX_PDF_PAGES and chars == 0 and images == 0 and drawings == 0:
        problems.append("the PDF has no extractable text")
    summary = f"pdf with {pages} pages and {chars:,} characters of text"
    return summary, problems


def _check_python(data: bytes, name: str) -> tuple[str, list[str]]:
    problems: list[str] = []
    try:
        compile(data, name, "exec")
    except SyntaxError as exc:
        problems.append(f"syntax error at line {exc.lineno}: {exc.msg}")
    lines = data.count(b"\n") + 1
    return f"python source, {lines:,} lines", problems


def _check_ifc(data: bytes, limit: int) -> tuple[str, list[str]]:
    text = data.decode("utf-8", "replace")
    problems: list[str] = []
    if not text.lstrip()[:64].startswith("ISO-10303-21"):
        problems.append("the header does not start with ISO-10303-21")
    if "END-ISO-10303-21" not in text[-4096:]:
        problems.append("the file does not end with END-ISO-10303-21")
    if "IFCPROJECT" not in text:
        problems.append("the model has no IFCPROJECT entity")
    # A name can hold '#99'; strip STEP strings before the reference scan.
    clean = re.sub(r"'(?:[^']|'')*'", "''", text)
    defined = {int(match) for match in re.findall(r"(?m)^#(\d+)=", clean)}
    used = {int(match) for match in re.findall(r"#(\d+)", clean)}
    missing = sorted(used - defined)
    if missing:
        shown = ", ".join(f"#{number}" for number in missing[:5])
        problems.append(
            f"{len(missing)} reference(s) point to no entity: {shown}"
        )
    return f"ifc model, {len(data):,} bytes", problems


def _check_json(data: bytes, lines: bool = False) -> tuple[str, list[str]]:
    if lines:
        text = data.decode("utf-8", "replace")
        rows = [line for line in text.splitlines() if line.strip()]
        for number, line in enumerate(rows, start=1):
            json.loads(line)
            if number > 1000:
                break
        return f"json lines, {len(rows):,} rows", []
    value = json.loads(data)
    kind = type(value).__name__
    return f"json {kind}", []


def _check_rows(data: bytes, delimiter: str) -> tuple[str, list[str]]:
    text = data.decode("utf-8", "replace")
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
    problems: list[str] = []
    if len(rows) < 2:
        problems.append("fewer than two rows")
    width = max((len(row) for row in rows), default=0)
    return f"table with {len(rows)} rows and {width} columns", problems


def _check_text(data: bytes) -> tuple[str, list[str]]:
    text = data.decode("utf-8", "replace").strip()
    problems: list[str] = []
    if not text:
        problems.append("the text file is empty")
    return f"text, {len(text):,} characters", problems


def _inspect(data: bytes, ext: str, limit: int, name: str) -> tuple[str, list[str]]:
    if ext == "zip":
        return _check_zip(data, limit)
    if ext in ("xlsx", "xlsm"):
        return _check_xlsx(data, limit)
    if ext == "docx":
        return _check_docx(data, limit)
    if ext == "pptx":
        return _check_pptx(data, limit)
    if ext == "pdf":
        return _check_pdf(data, limit)
    if ext == "py":
        return _check_python(data, name)
    if ext == "ifc":
        return _check_ifc(data, limit)
    if ext == "json":
        return _check_json(data)
    if ext == "jsonl":
        return _check_json(data, lines=True)
    if ext == "csv":
        return _check_rows(data, ",")
    if ext == "tsv":
        return _check_rows(data, "\t")
    if ext in ("md", "txt", "html", "xml", "yaml", "yml"):
        return _check_text(data)
    return f"{ext or 'unknown'} file, {len(data):,} bytes", []


def inspect(name: str, data: bytes, *, max_list: int = 12) -> Report:
    """Checks one deliverable and returns a short summary plus every problem."""
    if not data:
        return Report(name, False, "empty file (0 bytes)", ("the file is empty",))
    ext = _extension(name)
    try:
        summary, problems = _inspect(data, ext, max_list, name)
    except Exception as exc:  # a reader failure is the finding, not a crash
        summary = f"{ext or 'unknown'} file, {len(data):,} bytes"
        problems = [f"could not read it: {type(exc).__name__}: {exc}"]
    return Report(name, not problems, summary, tuple(problems))
