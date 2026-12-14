"""Document extraction that runs in the harness container, not the task container.

The task container has no internet and an unknown set of Python packages, but the
harness container has the packages in requirements.txt. Reading a file over the
protocol and parsing it here makes PDF drawings, DOCX specs, XLSX schedules, DXF
sheets, and IFC models readable even when the task image has no parser at all.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile

MAX_CHARS_DEFAULT = 24_000
MAX_IMAGE_PIXELS = 1600


def _cut(text: str, limit: int) -> str:
    """Truncates in the middle so both the header and the tail survive."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return (
        text[:half]
        + f"\n[... {len(text) - limit} characters cut; ask for a page or range ...]\n"
        + text[-half:]
    )


def kind(name: str, data: bytes) -> str:
    """Guesses a document type from the magic bytes and the file name."""
    head = data[:512]
    lowered = name.lower()
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK\x03\x04"):
        if b"word/" in data[:4096]:
            return "docx"
        if b"xl/" in data[:4096]:
            return "xlsx"
        if b"ppt/" in data[:4096]:
            return "pptx"
        return "zip"
    if head.startswith(b"ISO-10303-21"):
        return "ifc"
    if lowered.endswith(".dxf") or b"SECTION" in head[:2048] and b"ENTITIES" in data[:8192]:
        return "dxf"
    if head[:4] in (b"II*\x00", b"MM\x00*"):
        return "tiff"
    if head.startswith(b"\x89PNG") or head.startswith(b"\xff\xd8\xff") or head[:4] == b"GIF8":
        return "image"
    if b"\x00" in head:
        return "binary"
    return "text"


def _split_pages(spec: str, count: int) -> list[int] | None:
    """Parses a page spec like ``1-3,7`` into 0-based indexes."""
    if not spec or not spec.strip():
        return None
    pages: list[int] = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            first, _, last = part.partition("-")
            try:
                start, end = int(first), int(last)
            except ValueError:
                continue
            pages.extend(range(start - 1, end))
        else:
            try:
                pages.append(int(part) - 1)
            except ValueError:
                continue
    return [p for p in pages if 0 <= p < count] or None


def pdf_text(data: bytes, pages: str = "", limit: int = MAX_CHARS_DEFAULT) -> str:
    """Extracts page text and, where available, detected tables from a PDF."""
    import fitz  # PyMuPDF

    with fitz.open(stream=data, filetype="pdf") as doc:
        total = doc.page_count
        wanted = _split_pages(pages, total) or list(range(total))
        out = [f"PDF: {total} pages, showing {len(wanted)}"]
        for index in wanted:
            page = doc[index]
            out.append(f"\n===== page {index + 1} =====")
            text = page.get_text("text").strip()
            out.append(text if text else "(no extractable text; likely a scanned drawing)")
            try:
                tables = page.find_tables()
                for number, table in enumerate(tables.tables[:6], 1):
                    rows = table.extract()
                    if not rows:
                        continue
                    out.append(f"-- table {number} --")
                    for row in rows[:40]:
                        cells = ["" if c is None else str(c).replace("\n", " ") for c in row]
                        out.append(" | ".join(cells))
            except Exception:  # table detection is optional
                pass
            if len("\n".join(out)) > limit:
                break
    return _cut("\n".join(out), limit)


def pdf_render(data: bytes, page: str = "1", dpi: int = 110) -> tuple[bytes, str]:
    """Renders one PDF page to PNG for a vision-capable model."""
    import fitz

    match = re.search(r"\d+", page or "")
    index = max(1, int(match.group())) - 1 if match else 0
    with fitz.open(stream=data, filetype="pdf") as doc:
        index = min(index, doc.page_count - 1)
        pix = doc[index].get_pixmap(dpi=dpi)
        png = pix.tobytes("png")
    return shrink(png), f"page {index + 1}"


def shrink(png: bytes) -> bytes:
    """Downscales a large PNG to bound image tokens and frame size."""
    try:
        from PIL import Image

        image = Image.open(io.BytesIO(png))
        if max(image.size) <= MAX_IMAGE_PIXELS:
            return png
        scale = MAX_IMAGE_PIXELS / max(image.size)
        image = image.resize(
            (max(1, int(image.width * scale)), max(1, int(image.height * scale)))
        )
        out = io.BytesIO()
        image.save(out, format="JPEG", quality=82)
        return out.getvalue()
    except Exception:
        return png


def docx_text(data: bytes, limit: int = MAX_CHARS_DEFAULT) -> str:
    """Extracts paragraphs and tables from a DOCX file."""
    from docx import Document

    doc = Document(io.BytesIO(data))
    out: list[str] = ["DOCX"]
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if text:
            out.append(text)
    for number, table in enumerate(doc.tables, 1):
        out.append(f"\n-- table {number} --")
        for row in table.rows[:80]:
            out.append(" | ".join(cell.text.strip() for cell in row.cells))
    return _cut("\n".join(out), limit)


def _pptx_shape_text(shapes, out: list[str], depth: int = 0) -> None:
    """Adds one slide's text frames, tables, and grouped shapes to `out`."""
    for shape in shapes:
        if getattr(shape, "has_text_frame", False):
            text = shape.text_frame.text.strip()
            if text:
                out.append(text)
        if getattr(shape, "has_table", False):
            out.append("-- table --")
            for row in list(shape.table.rows)[:80]:
                cells = [cell.text.strip().replace("\n", " ") for cell in row.cells]
                out.append(" | ".join(cells))
        inner = getattr(shape, "shapes", None)
        if inner is not None and depth < 2:
            _pptx_shape_text(inner, out, depth + 1)


def pptx_text(data: bytes, limit: int = MAX_CHARS_DEFAULT) -> str:
    """Extracts slide text, table cells, and speaker notes from a PPTX file."""
    from pptx import Presentation

    deck = Presentation(io.BytesIO(data))
    out = [f"PPTX: {len(deck.slides)} slides"]
    for number, slide in enumerate(deck.slides, 1):
        out.append(f"\n===== slide {number} =====")
        _pptx_shape_text(slide.shapes, out)
        notes = getattr(slide, "notes_slide", None)
        frame = getattr(notes, "notes_text_frame", None)
        text = frame.text.strip() if frame is not None else ""
        if text:
            out.append(f"\n-- notes --\n{text}")
    return _cut("\n".join(out), limit)


def xlsx_text(
    data: bytes, sheet: str = "", limit: int = MAX_CHARS_DEFAULT, formulas: bool = False
) -> str:
    """Extracts sheets, dimensions, and cell values (or formulas) from XLSX."""
    from openpyxl import load_workbook

    book = load_workbook(io.BytesIO(data), data_only=not formulas, read_only=True)
    out = [f"XLSX: {len(book.sheetnames)} sheets: {', '.join(book.sheetnames)}"]
    names = [sheet] if sheet and sheet in book.sheetnames else list(book.sheetnames)
    for name in names:
        ws = book[name]
        rows = ws.iter_rows(values_only=True)
        out.append(
            f"\n===== sheet {name} ({ws.max_row or 0} rows x {ws.max_column or 0} cols) ====="
        )
        shown = 0
        for row in rows:
            if all(cell is None for cell in row):
                continue
            cells = ["" if cell is None else str(cell) for cell in row]
            out.append("\t".join(cells))
            shown += 1
            if shown >= 300 or len("\n".join(out)) > limit:
                break
        if shown >= 300:
            out.append("[... sheet truncated at 300 non-empty rows ...]")
    return _cut("\n".join(out), limit)


def csv_text(data: bytes, limit: int = MAX_CHARS_DEFAULT) -> str:
    """Shows a CSV/TSV as a delimited text table with its header."""
    text = data.decode("utf-8", "replace")
    try:
        dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
        delimiter = dialect.delimiter
    except Exception:
        delimiter = ","
    rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))[:400]
    width = max((len(r) for r in rows), default=0)
    out = [f"CSV: delimiter {delimiter!r}, {width} columns"]
    for row in rows:
        out.append(" | ".join(row))
    return _cut("\n".join(out), limit)


def dxf_text(data: bytes, limit: int = MAX_CHARS_DEFAULT) -> str:
    """Summarises a DXF drawing: layers, entity counts, text, and dimensions."""
    import ezdxf

    try:
        doc = ezdxf.read(io.BytesIO(data))
    except TypeError:  # an ASCII DXF needs a text stream, not bytes
        doc = ezdxf.read(io.StringIO(data.decode("utf-8", "replace")))
    space = doc.modelspace()
    counts: dict[str, int] = {}
    layers: dict[str, int] = {}
    texts: list[str] = []
    dims: list[str] = []
    for entity in space:
        kind = entity.dxftype()
        counts[kind] = counts.get(kind, 0) + 1
        layers[entity.dxf.get("layer", "0")] = (
            layers.get(entity.dxf.get("layer", "0"), 0) + 1
        )
        if kind in ("TEXT", "MTEXT"):
            value = entity.dxf.get("text", "") or entity.plain_text()
            if value.strip():
                texts.append(value.strip().replace("\n", " ")[:200])
        elif kind == "DIMENSION":
            measurement = entity.dxf.get("actual_measurement")
            label = entity.dxf.get("text", "") or ""
            if measurement is not None:
                dims.append(f"{label or ''} {measurement:.3f}".strip())
    out = [f"DXF: {doc.dxfversion}, units={doc.header.get('$INSUNITS', 'unset')}"]
    out.append("entities: " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    out.append("layers: " + ", ".join(f"{k}={v}" for k, v in sorted(layers.items())))
    if texts:
        out.append("\n-- text (first 200) --")
        out.extend(texts[:200])
    if dims:
        out.append("\n-- dimensions (first 100) --")
        out.extend(dims[:100])
    return _cut("\n".join(out), limit)


def ifc_text(data: bytes, limit: int = MAX_CHARS_DEFAULT) -> str:
    """Summarises an IFC STEP file without ifcopenshell: schema, types, storeys,
    spaces, and property sets."""
    text = data.decode("latin-1", "replace")
    schema = re.search(r"FILE_SCHEMA\s*\(\s*\(\s*'([^']+)'", text)
    counts: dict[str, int] = {}
    for match in re.finditer(r"=([A-Z0-9_]+)\(", text):
        counts[match.group(1)] = counts.get(match.group(1), 0) + 1
    out = [f"IFC: schema {schema.group(1) if schema else 'unknown'}, {len(text)} chars"]
    top = sorted(counts.items(), key=lambda kv: -kv[1])[:40]
    out.append("entity counts: " + ", ".join(f"{k}={v}" for k, v in top))
    # A storey or space is 'guid', $, 'Name' (the second field is optional).
    storeys = re.findall(
        r"IFCBUILDINGSTOREY\s*\(\s*'[^']*'\s*,\s*[^,]*,\s*'([^']*)'", text
    )
    if storeys:
        out.append("storeys: " + ", ".join(sorted(set(storeys))))
    spaces = re.findall(
        r"IFCSPACE\s*\(\s*'[^']*'\s*,\s*[^,]*,\s*'([^']*)'", text
    )
    if spaces:
        out.append(f"spaces: {len(spaces)}; first: " + ", ".join(sorted(set(spaces))[:20]))
    props = re.findall(
        r"IFCPROPERTYSINGLEVALUE\s*\(\s*'([^']*)'.*?,\s*([^,()]+(?:\([^)]*\))?)\s*\)",
        text,
    )
    if props:
        out.append("\n-- property values (first 150) --")
        for name, value in props[:150]:
            out.append(f"{name} = {value.strip()[:80]}")
    return _cut("\n".join(out), limit)


def plain_text(data: bytes, limit: int = MAX_CHARS_DEFAULT) -> str:
    """Returns decoded text, with a note when the bytes are not UTF-8."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("latin-1", "replace")
        text = "[decoded as latin-1; the file may be binary]\n" + text
    return _cut(text, limit)


def binary_info(data: bytes, limit: int = 4000) -> str:
    """Describes an unknown binary and shows its printable strings."""
    strings = re.findall(rb"[\x20-\x7e]{6,}", data[:2_000_000])
    shown = [s.decode("ascii", "replace")[:160] for s in strings[:120]]
    return _cut(
        f"Binary file: {len(data)} bytes, {len(strings)} printable strings\n"
        + "\n".join(shown),
        limit,
    )


ZIP_MEMBER_LIMIT = 8_000_000
ZIP_TEXT_KINDS = {
    "txt", "md", "rst", "csv", "tsv", "json", "jsonl", "py", "yaml", "yml",
    "xml", "html", "htm", "log", "ini", "toml", "cfg", "sql", "ifc", "dxf",
}
ZIP_PARSED_KINDS = {"pdf", "docx", "xlsx"}


def zip_text(data: bytes, limit: int = MAX_CHARS_DEFAULT) -> str:
    """Lists a zip archive and reads the text of its small members here.

    A task image may have no `unzip`, and a package of drawings, specs, and
    schedules is common in this domain. The listing always shows every name;
    small members are parsed with the harness's own readers, so the model sees
    the contents without shell work.
    """
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return "The file starts like a zip but cannot be opened as one."
    entries = archive.infolist()
    files = [entry for entry in entries if not entry.is_dir()]
    out = [f"ZIP archive: {len(files)} files, {len(entries)} entries, {len(data):,} bytes"]
    unsafe = [
        entry.filename
        for entry in entries
        if entry.filename.startswith(("/", "\\"))
        or ".." in entry.filename.replace("\\", "/").split("/")
    ]
    if unsafe:
        out.append("Unsafe member path(s): " + ", ".join(unsafe[:8]))
    for entry in files[:200]:
        out.append(f"- {entry.filename} ({entry.file_size:,} bytes)")
    if len(files) > 200:
        out.append(f"- ... and {len(files) - 200} more files")

    budget = min(limit, 16_000)
    shown = 0
    for entry in files:
        if shown >= 8 or budget <= 600:
            break
        name = entry.filename
        suffix = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        if suffix not in ZIP_TEXT_KINDS and suffix not in ZIP_PARSED_KINDS:
            continue
        if entry.file_size > ZIP_MEMBER_LIMIT:
            continue
        try:
            raw = archive.read(entry)
        except Exception as exc:  # noqa: BLE001 - a bad member is data
            out.append(f"\n-- {name} --\n(cannot read it: {exc})")
            continue
        try:
            if suffix == "pdf":
                body = pdf_text(raw, "", min(4000, budget))
            elif suffix == "docx":
                body = docx_text(raw, min(4000, budget))
            elif suffix == "xlsx":
                body = xlsx_text(raw, min(4000, budget))
            elif suffix == "ifc":
                body = ifc_text(raw, min(4000, budget))
            elif suffix == "dxf":
                body = dxf_text(raw, min(4000, budget))
            else:
                body = plain_text(raw, min(4000, budget))
        except Exception as exc:  # noqa: BLE001 - a bad member is data
            body = f"(parse failed: {type(exc).__name__}: {exc})"
        out.append(f"\n-- {name} --\n{body}")
        budget -= len(body)
        shown += 1
    return _cut("\n".join(out), limit)


def summarize(name: str, data: bytes, limit: int = MAX_CHARS_DEFAULT, page: str = "") -> str:
    """Extracts the best text view of `data` according to its detected type."""
    detected = kind(name, data)
    try:
        if detected == "pdf":
            return pdf_text(data, page, limit)
        if detected == "docx":
            return docx_text(data, limit)
        if detected == "pptx":
            return pptx_text(data, limit)
        if detected == "xlsx":
            return xlsx_text(data, limit)
        if detected == "dxf":
            return dxf_text(data, limit)
        if detected == "ifc":
            return ifc_text(data, limit)
        if detected == "zip":
            return zip_text(data, limit)
        if detected in ("image", "tiff"):
            return (
                f"Image: {len(data)} bytes. Use extract mode=image to view it as a "
                "picture, or bash with Python/PIL for pixel work."
            )
        if detected == "binary":
            return binary_info(data, limit)
        return plain_text(data, limit)
    except ImportError as exc:
        return f"({detected} parser unavailable: {exc}) Use bash to inspect the file."
    except Exception as exc:  # malformed documents must not end the task
        return f"({detected} parse failed: {type(exc).__name__}: {exc}) Try bash."
