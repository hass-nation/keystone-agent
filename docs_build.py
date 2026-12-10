"""Builds Office, PDF, ZIP, and IFC deliverables in the harness container.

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
IFC4  {"storeys": [{"name": "Level 1", "elevation": 0}],
        "walls": [{"name": "W1", "storey": "Level 1", "x0": 0, "y0": 0, "x1": 10,
                   "y1": 0, "height": 3, "thickness": 0.2}],
        "slabs": [{"name": "S1", "storey": "Level 1",
                   "outline": [[0, 0], [10, 0], [10, 10], [0, 10]], "thickness": 0.2}],
        "spaces": [{"name": "Room", "storey": "Level 1",
                   "outline": [[0, 0], [10, 0], [10, 10], [0, 10]], "height": 3}],
        "columns": [{"name": "C1", "storey": "Level 1", "x": 5, "y": 5,
                     "size": 0.5, "height": 3}]}

All IFC lengths are metres. The builder numbers every STEP entity, so the
model never has to track references, and writes a valid spatial hierarchy
(project, site, building, storeys) with extruded solids.

`patch()` copies a template workbook or memo and applies field edits, so the
sheet names, styles, formulas, and headings of the template survive.
"""

from __future__ import annotations

import hashlib
import io
import math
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


IFC_ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz_$"
IFC_TIMESTAMP = "2026-01-01T00:00:00"


def _real(value: Any, what: str = "value") -> str:
    """Formats a number as a STEP real, always with a decimal point."""
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{what} must be a number, not {value!r}") from exc
    if not math.isfinite(number):
        raise ValueError(f"{what} must be finite")
    text = f"{number:.6f}".rstrip("0")
    return text if "." in text else text + "."


def _text(value: Any) -> str:
    """Formats an IFC string: quotes, backslashes, and non-ASCII escapes.

    STEP strings are ISO 8859-1, so a character outside it must travel as a
    `\\X2\\` UTF-16 hex escape, or readers decode the bytes as Latin-1.
    """
    parts = []
    for char in str(value):
        if char == "'":
            parts.append("''")
        elif char == "\\":
            parts.append("\\\\")
        elif ord(char) < 128:
            parts.append(char)
        else:
            parts.append("\\X2\\" + char.encode("utf-16-be").hex().upper() + "\\X0\\")
    return "'" + "".join(parts) + "'"


def _enum(value: Any, fallback: str) -> str:
    """Formats an IFC enum; accepts FLOOR, .FLOOR., or nothing."""
    text = str(value or fallback).strip().upper()
    if text.startswith(".") and text.endswith("."):
        return text
    return "." + text.strip(".") + "."


def _point(x: Any, y: Any, z: Any | None = None) -> str:
    """Formats a cartesian point body, with or without z."""
    coords = f"({_real(x, 'x')},{_real(y, 'y')}"
    if z is not None:
        coords += f",{_real(z, 'z')}"
    return coords + ")"


def _ifc_guid(seed: str) -> str:
    """Returns a stable 22-character IFC GlobalId for a seed."""
    number = int.from_bytes(hashlib.sha256(seed.encode("utf-8")).digest()[:16], "big")
    chars = []
    for _ in range(22):
        chars.append(IFC_ALPHABET[number & 63])
        number >>= 6
    return "'" + "".join(reversed(chars)) + "'"


def _area(points: list[list[float]]) -> float:
    """Returns the area of a closed polygon, by the shoelace formula."""
    total = 0.0
    for index, (x1, y1) in enumerate(points):
        x2, y2 = points[(index + 1) % len(points)]
        total += x1 * y2 - x2 * y1
    return abs(total) / 2.0


def _outline(raw: Any, what: str) -> list[list[float]]:
    """Reads an [[x, y], ...] polygon and rejects a shape that is not one."""
    if not isinstance(raw, list) or len(raw) < 3:
        raise ValueError(f"{what} needs outline [[x, y], ...] with at least 3 points")
    points = []
    for item in raw:
        if not isinstance(item, (list, tuple)) or len(item) != 2:
            raise ValueError(f"{what} outline points must be [x, y] pairs")
        points.append([float(item[0]), float(item[1])])
    if _area(points) < 1e-9:
        raise ValueError(f"{what} outline encloses no area")
    return points


class _Step:
    """Collects numbered STEP entities."""

    def __init__(self) -> None:
        self.lines: list[str] = []

    def add(self, body: str) -> str:
        number = len(self.lines) + 1
        self.lines.append(f"#{number}={body};")
        return f"#{number}"


def build_ifc(spec: dict[str, Any]) -> bytes:
    """Builds an IFC4 STEP model from a compact spec, in metres.

    The model carries the hierarchy the schema requires (project, site,
    building, storeys), an SI unit assignment, one Body context, and extruded
    geometry for walls, slabs, columns, and spaces. Every element is contained
    in its storey and carries the matching common property set, so a checker
    can find names, areas, and external flags without guessing.
    """
    if not isinstance(spec, dict):
        raise ValueError("ifc spec must be a JSON object")
    storeys = spec.get("storeys") or [{"name": "Level 1", "elevation": 0.0}]
    if not isinstance(storeys, list) or not storeys:
        raise ValueError("ifc spec needs a non-empty 'storeys' list")
    levels: dict[str, float] = {}
    for item in storeys:
        if not isinstance(item, dict) or not str(item.get("name") or "").strip():
            raise ValueError("each storey needs a name")
        name = str(item["name"]).strip()
        if name in levels:
            raise ValueError(f"two storeys are named {name!r}")
        levels[name] = float(item.get("elevation") or 0.0)
    groups = {
        key: spec.get(key) or []
        for key in ("walls", "slabs", "spaces", "columns")
    }
    for key, items in groups.items():
        if not isinstance(items, list):
            raise ValueError(f"'{key}' must be a list")
        for item in items:
            if not isinstance(item, dict):
                raise ValueError(f"each entry in '{key}' must be an object")
    if sum(len(items) for items in groups.values()) > 4000:
        raise ValueError("the spec has more than 4000 elements; split the model")

    project_name = str(spec.get("name") or spec.get("project") or "Building model")
    file_name = str(spec.get("filename") or project_name.strip().replace(" ", "_") + ".ifc")
    out = _Step()

    person = out.add("IFCPERSON($,'Keystone',$,$,$,$,$,$)")
    org = out.add("IFCORGANIZATION($,'Keystone',$,$,$)")
    who = out.add(f"IFCPERSONANDORGANIZATION({person},{org},$)")
    app = out.add(f"IFCAPPLICATION({org},'1.0','Keystone','KS')")
    owner = out.add(f"IFCOWNERHISTORY({who},{app},$,.ADDED.,$,$,$,0)")

    metre = out.add("IFCSIUNIT(*,.LENGTHUNIT.,$,.METRE.)")
    square = out.add("IFCSIUNIT(*,.AREAUNIT.,$,.SQUARE_METRE.)")
    cubic = out.add("IFCSIUNIT(*,.VOLUMEUNIT.,$,.CUBIC_METRE.)")
    units = out.add(f"IFCUNITASSIGNMENT(({metre},{square},{cubic}))")

    origin = out.add(f"IFCCARTESIANPOINT({_point(0, 0, 0)})")
    up = out.add("IFCDIRECTION((0.,0.,1.))")
    xaxis = out.add("IFCDIRECTION((1.,0.,0.))")
    world = out.add(f"IFCAXIS2PLACEMENT3D({origin},{up},{xaxis})")
    context = out.add(f"IFCGEOMETRICREPRESENTATIONCONTEXT($,'Model',3,1.E-05,{world},$)")
    body = out.add(
        "IFCGEOMETRICREPRESENTATIONSUBCONTEXT('Body','Model',*,*,*,*,"
        f"{context},$,.MODEL_VIEW.,$)"
    )

    site_place = out.add(f"IFCLOCALPLACEMENT($,{world})")
    project = out.add(
        f"IFCPROJECT({_ifc_guid(project_name + '|project')},{owner},"
        f"{_text(project_name)},$,$,$,$,({context}),{units})"
    )
    site = out.add(
        f"IFCSITE({_ifc_guid('site')},{owner},{_text(spec.get('site') or 'Site')},"
        f"$,$,{site_place},$,$,.ELEMENT.,$,$,$,$,$)"
    )
    building_place = out.add(f"IFCLOCALPLACEMENT({site_place},{world})")
    building = out.add(
        f"IFCBUILDING({_ifc_guid('building')},{owner},"
        f"{_text(spec.get('building') or project_name)},$,$,{building_place},"
        "$,$,.ELEMENT.,$,$,$)"
    )
    out.add(
        f"IFCRELAGGREGATES({_ifc_guid('rel|project|site')},{owner},$,$,"
        f"{project},({site}))"
    )
    out.add(
        f"IFCRELAGGREGATES({_ifc_guid('rel|site|building')},{owner},$,$,"
        f"{site},({building}))"
    )

    storey_places: dict[str, str] = {}
    storey_entities: dict[str, str] = {}
    for name, elevation in levels.items():
        level_point = out.add(f"IFCCARTESIANPOINT({_point(0, 0, elevation)})")
        axis = out.add(f"IFCAXIS2PLACEMENT3D({level_point},{up},{xaxis})")
        place = out.add(f"IFCLOCALPLACEMENT({building_place},{axis})")
        storey_places[name] = place
        storey_entities[name] = out.add(
            f"IFCBUILDINGSTOREY({_ifc_guid('storey|' + name)},{owner},"
            f"{_text(name)},$,$,{place},$,$,.ELEMENT.,{_real(elevation, 'elevation')})"
        )
    out.add(
        f"IFCRELAGGREGATES({_ifc_guid('rel|building|storeys')},{owner},$,$,"
        f"{building},({','.join(storey_entities.values())}))"
    )

    contained: dict[str, list[str]] = {name: [] for name in levels}

    def level_of(item: dict[str, Any], what: str) -> str:
        name = str(item.get("storey") or next(iter(levels))).strip()
        if name not in levels:
            raise ValueError(
                f"{what} names storey {name!r}; the storeys are " + ", ".join(levels)
            )
        return name

    def element_place(storey: str) -> str:
        return out.add(f"IFCLOCALPLACEMENT({storey_places[storey]},{world})")

    def shape(profile: str, position: str, depth: float, what: str) -> str:
        solid = out.add(
            f"IFCEXTRUDEDAREASOLID({profile},{position},{up},"
            f"{_real(depth, what + ' depth')})"
        )
        representation = out.add(
            f"IFCSHAPEREPRESENTATION({body},'Body','SweptSolid',({solid}))"
        )
        return out.add(f"IFCPRODUCTDEFINITIONSHAPE($,$,({representation}))")

    def common(product: str, pset: str, item: dict[str, Any], extras: list[tuple[str, str]]) -> None:
        props = [
            out.add(
                "IFCPROPERTYSINGLEVALUE('IsExternal',$,"
                f"IFCBOOLEAN({'.T.' if item.get('is_external') else '.F.'}),$)"
            )
        ]
        for prop, value in extras:
            props.append(out.add(f"IFCPROPERTYSINGLEVALUE({_text(prop)},$,{value},$)"))
        pset_id = out.add(
            f"IFCPROPERTYSET({_ifc_guid('pset|' + pset + '|' + product)},{owner},"
            f"{_text(pset)},$,({','.join(props)}))"
        )
        out.add(
            f"IFCRELDEFINESBYPROPERTIES({_ifc_guid('props|' + product)},{owner},"
            f"$,$,({product}),{pset_id})"
        )

    for index, item in enumerate(groups["walls"], start=1):
        name = str(item.get("name") or f"Wall {index}")
        storey = level_of(item, f"wall {name!r}")
        x0, y0 = float(item.get("x0") or 0.0), float(item.get("y0") or 0.0)
        x1, y1 = float(item.get("x1") or 0.0), float(item.get("y1") or 0.0)
        length = math.hypot(x1 - x0, y1 - y0)
        if length < 1e-6:
            raise ValueError(f"wall {name!r} has zero length")
        thickness = (
            float(item["thickness"]) if item.get("thickness") is not None else 0.2
        )
        height = float(item["height"]) if item.get("height") is not None else 3.0
        if thickness <= 0 or height <= 0:
            raise ValueError(f"wall {name!r} needs a positive thickness and height")
        base = (
            float(item["base"]) if item.get("base") is not None else levels[storey]
        )
        anchor = out.add(f"IFCCARTESIANPOINT({_point(x0, y0, base - levels[storey])})")
        direction = out.add(
            f"IFCDIRECTION(({_real((x1 - x0) / length, 'direction')},"
            f"{_real((y1 - y0) / length, 'direction')},0.))"
        )
        place = out.add(f"IFCAXIS2PLACEMENT3D({anchor},{up},{direction})")
        center = out.add(f"IFCCARTESIANPOINT({_point(length / 2, 0)})")
        profile_place = out.add(f"IFCAXIS2PLACEMENT2D({center},$)")
        profile = out.add(
            f"IFCRECTANGLEPROFILEDEF(.AREA.,$,{profile_place},"
            f"{_real(length, 'length')},{_real(thickness, 'thickness')})"
        )
        defined = shape(profile, place, height, "wall")
        product = out.add(
            f"IFCWALL({_ifc_guid(f'wall|{index}|' + name)},{owner},{_text(name)},$,$,"
            f"{element_place(storey)},{defined},$,"
            f"{_enum(item.get('predefined'), '.SOLIDWALL.')})"
        )
        contained[storey].append(product)
        common(product, "Pset_WallCommon", item, [("LoadBearing", "IFCBOOLEAN(.T.)")])

    for index, item in enumerate(groups["slabs"], start=1):
        name = str(item.get("name") or f"Slab {index}")
        storey = level_of(item, f"slab {name!r}")
        points = _outline(item.get("outline"), f"slab {name!r}")
        thickness = (
            float(item["thickness"]) if item.get("thickness") is not None else 0.2
        )
        if thickness <= 0:
            raise ValueError(f"slab {name!r} needs a positive thickness")
        base = (
            float(item["base"]) if item.get("base") is not None else levels[storey]
        )
        curve_points = [
            out.add(f"IFCCARTESIANPOINT({_point(x, y)})") for x, y in points
        ]
        curve_points.append(curve_points[0])
        polyline = out.add(f"IFCPOLYLINE(({','.join(curve_points)}))")
        profile = out.add(f"IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$,{polyline})")
        anchor = out.add(f"IFCCARTESIANPOINT({_point(0, 0, base - levels[storey])})")
        place = out.add(f"IFCAXIS2PLACEMENT3D({anchor},{up},{xaxis})")
        defined = shape(profile, place, thickness, "slab")
        product = out.add(
            f"IFCSLAB({_ifc_guid(f'slab|{index}|' + name)},{owner},{_text(name)},$,$,"
            f"{element_place(storey)},{defined},$,"
            f"{_enum(item.get('predefined'), '.FLOOR.')})"
        )
        contained[storey].append(product)
        common(
            product,
            "Pset_SlabCommon",
            item,
            [("LoadBearing", "IFCBOOLEAN(.T.)")],
        )

    for index, item in enumerate(groups["columns"], start=1):
        name = str(item.get("name") or f"Column {index}")
        storey = level_of(item, f"column {name!r}")
        size = float(item["size"]) if item.get("size") is not None else 0.5
        height = float(item["height"]) if item.get("height") is not None else 3.0
        if size <= 0 or height <= 0:
            raise ValueError(f"column {name!r} needs a positive size and height")
        base = (
            float(item["base"]) if item.get("base") is not None else levels[storey]
        )
        x, y = float(item.get("x") or 0.0), float(item.get("y") or 0.0)
        profile = out.add(
            f"IFCRECTANGLEPROFILEDEF(.AREA.,$,$,{_real(size, 'size')},"
            f"{_real(size, 'size')})"
        )
        anchor = out.add(f"IFCCARTESIANPOINT({_point(x, y, base - levels[storey])})")
        place = out.add(f"IFCAXIS2PLACEMENT3D({anchor},{up},{xaxis})")
        defined = shape(profile, place, height, "column")
        product = out.add(
            f"IFCCOLUMN({_ifc_guid(f'column|{index}|' + name)},{owner},{_text(name)},$,$,"
            f"{element_place(storey)},{defined},$,"
            f"{_enum(item.get('predefined'), '.COLUMN.')})"
        )
        contained[storey].append(product)
        common(
            product,
            "Pset_ColumnCommon",
            item,
            [("LoadBearing", "IFCBOOLEAN(.T.)")],
        )

    for index, item in enumerate(groups["spaces"], start=1):
        name = str(item.get("name") or f"Space {index}")
        storey = level_of(item, f"space {name!r}")
        points = _outline(item.get("outline"), f"space {name!r}")
        height = float(item["height"]) if item.get("height") is not None else 3.0
        if height <= 0:
            raise ValueError(f"space {name!r} needs a positive height")
        base = (
            float(item["base"]) if item.get("base") is not None else levels[storey]
        )
        curve_points = [
            out.add(f"IFCCARTESIANPOINT({_point(x, y)})") for x, y in points
        ]
        curve_points.append(curve_points[0])
        polyline = out.add(f"IFCPOLYLINE(({','.join(curve_points)}))")
        profile = out.add(f"IFCARBITRARYCLOSEDPROFILEDEF(.AREA.,$,{polyline})")
        anchor = out.add(f"IFCCARTESIANPOINT({_point(0, 0, base - levels[storey])})")
        place = out.add(f"IFCAXIS2PLACEMENT3D({anchor},{up},{xaxis})")
        defined = shape(profile, place, height, "space")
        product = out.add(
            f"IFCSPACE({_ifc_guid(f'space|{index}|' + name)},{owner},{_text(name)},$,$,"
            f"{element_place(storey)},{defined},$,.ELEMENT.,"
            f"{_enum(item.get('predefined'), '.SPACE.')},$)"
        )
        contained[storey].append(product)
        common(
            product,
            "Pset_SpaceCommon",
            item,
            [("GrossPlannedArea", f"IFCAREAMEASURE({_real(_area(points))})")],
        )

    for storey, products in contained.items():
        if products:
            out.add(
                f"IFCRELCONTAINEDINSPATIALSTRUCTURE("
                f"{_ifc_guid('contain|' + storey)},{owner},'Contents',$,"
                f"({','.join(products)}),{storey_entities[storey]})"
            )

    lines = [
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION(('ViewDefinition [CoordinationView]'),'2;1');",
        f"FILE_NAME({_text(file_name)},{_text(IFC_TIMESTAMP)},(''),(''),"
        "'Keystone','Keystone','');",
        "FILE_SCHEMA(('IFC4'));",
        "ENDSEC;",
        "DATA;",
        *out.lines,
        "ENDSEC;",
        "END-ISO-10303-21;",
    ]
    return ("\n".join(lines) + "\n").encode("utf-8")


BUILDERS = {
    "xlsx": build_xlsx,
    "docx": build_docx,
    "pdf": build_pdf,
    "zip": build_zip,
    "ifc": build_ifc,
}


def build(fmt: str, spec: dict[str, Any]) -> bytes:
    """Dispatches on format and returns the file bytes."""
    builder = BUILDERS.get(fmt.lower())
    if builder is None:
        raise ValueError(f"unsupported format {fmt}; use xlsx, docx, pdf, zip, or ifc")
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
