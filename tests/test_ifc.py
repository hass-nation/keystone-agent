"""Checks docs_build.build_ifc: a valid IFC4 model, safe inputs, clear errors.

The dev set asks for one IFC model. A model that a checker cannot open scores
nothing, so the builder numbers every STEP entity and writes the spatial
hierarchy, units, geometry, and property sets. If the optional `ifcopenshell`
wheel is installed, this suite also opens the file with it and runs the schema
validation; CI installs it.

Run: .venv/Scripts/python.exe tests/test_ifc.py
"""

from __future__ import annotations

import asyncio
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import deliverables  # noqa: E402
from agent_config import Config  # noqa: E402
from docs_build import build, build_ifc  # noqa: E402
from state import Manifest  # noqa: E402
from tools import Toolbox  # noqa: E402

try:  # optional: the dev machine and the CI test job install it
    import ifcopenshell
    import ifcopenshell.validate as ifc_validate
except Exception:  # noqa: BLE001 - any import failure means "not available"
    ifcopenshell = None
    ifc_validate = None

SPEC = {
    "name": "Data Center Block A",
    "storeys": [
        {"name": "Level 1", "elevation": 0.0},
        {"name": "Roof", "elevation": 6.0},
    ],
    "walls": [
        {
            "name": "Wall north",
            "storey": "Level 1",
            "x0": 0,
            "y0": 0,
            "x1": 60,
            "y1": 0,
            "height": 6,
            "thickness": 0.3,
            "is_external": True,
        },
        {
            "name": "Wall east",
            "storey": "Level 1",
            "x0": 60,
            "y0": 0,
            "x1": 60,
            "y1": 40,
            "height": 6,
            "thickness": 0.3,
        },
    ],
    "slabs": [
        {
            "name": "Slab on grade",
            "storey": "Level 1",
            "outline": [[0, 0], [60, 0], [60, 40], [0, 40]],
            "thickness": 0.3,
        },
        {
            "name": "Roof deck",
            "storey": "Roof",
            "outline": [[0, 0], [60, 0], [60, 40], [0, 40]],
            "thickness": 0.2,
        },
    ],
    "columns": [
        {"name": "C1", "storey": "Level 1", "x": 10, "y": 10, "size": 0.6, "height": 6}
    ],
    "spaces": [
        {
            "name": "Hall 1",
            "storey": "Level 1",
            "outline": [[1, 1], [59, 1], [59, 39], [1, 39]],
            "height": 6,
        },
        {
            "name": "Hall 2",
            "storey": "Level 1",
            "outline": [[2, 2], [12, 2], [12, 12], [2, 12]],
            "height": 3,
        },
    ],
}


def refusal(spec: dict) -> str:
    """Returns the error text from build_ifc, or '' when it did not refuse."""
    try:
        build_ifc(spec)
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

    data = build_ifc(SPEC)
    text = data.decode("utf-8")
    check("build dispatches on ifc", build("ifc", SPEC) == data)
    check("build is deterministic", build_ifc(SPEC) == data)
    check(
        "the file is a closed STEP exchange file",
        text.startswith("ISO-10303-21;")
        and "FILE_SCHEMA(('IFC4'))" in text
        and text.rstrip().endswith("END-ISO-10303-21;"),
    )

    defined = [int(number) for number in re.findall(r"(?m)^#(\d+)=", text)]
    used = {int(number) for number in re.findall(r"#(\d+)", text)}
    check(
        "every entity number is unique",
        len(defined) == len(set(defined)),
        f"{len(defined)} ids, {len(set(defined))} unique",
    )
    check(
        "every reference points to an entity",
        not (used - set(defined)),
        str(sorted(used - set(defined))[:5]),
    )

    for kind, expected in (
        ("IFCPROJECT", 1),
        ("IFCSITE", 1),
        ("IFCBUILDING", 1),
        ("IFCBUILDINGSTOREY", 2),
        ("IFCWALL", 2),
        ("IFCSLAB", 2),
        ("IFCCOLUMN", 1),
        ("IFCSPACE", 2),
    ):
        found = text.count(f"={kind}(")
        check(f"{kind} count is {expected}", found == expected, str(found))

    guids = re.findall(r"=[A-Z0-9_]+\('([0-9A-Za-z_$]{22})'", text)
    check(
        "every GlobalId is 22 characters and unique",
        len(guids) == len(set(guids)) and len(guids) > 10,
        str(len(guids)),
    )
    check(
        "the space area is computed from its outline",
        "IFCAREAMEASURE(2204.)" in text,
        "2204 not found",
    )
    check("walls keep their names", "'Wall north'" in text and "'Wall east'" in text)

    duplicate = {
        **SPEC,
        "walls": [
            dict(SPEC["walls"][0], name="Wall"),
            dict(SPEC["walls"][1], name="Wall"),
        ],
    }
    duplicate_guids = re.findall(
        r"=[A-Z0-9_]+\('([0-9A-Za-z_$]{22})'", build_ifc(duplicate).decode("utf-8")
    )
    check(
        "duplicate names still get unique GlobalIds",
        len(duplicate_guids) == len(set(duplicate_guids)),
        f"{len(duplicate_guids) - len(set(duplicate_guids))} duplicate(s)",
    )

    zone = {**SPEC, "spaces": [{**SPEC["spaces"][0], "name": "Zone #99"}]}
    zone_report = deliverables.inspect("model.ifc", build_ifc(zone))
    check("a # inside a name is not a reference", zone_report.ok, str(zone_report.problems))

    enum = {**SPEC, "slabs": [{**SPEC["slabs"][0], "predefined": "floor"}]}
    check(
        "a bare enum is written with dots",
        ",.FLOOR.)" in build_ifc(enum).decode("utf-8"),
    )

    accented = {**SPEC, "spaces": [{**SPEC["spaces"][0], "name": "Caf\u00e9 Hall"}]}
    check(
        "a non-ASCII name is escaped for STEP",
        "Caf\\X2\\00E9\\X0\\ Hall" in build_ifc(accented).decode("utf-8"),
    )

    report = deliverables.inspect("/app/files/model.ifc", data)
    check("check_deliverable accepts the model", report.ok, report.summary)

    broken = "\n".join(
        line for line in text.splitlines() if not line.startswith("#5=")
    )
    broken_report = deliverables.inspect("model.ifc", broken.encode("utf-8"))
    check(
        "check_deliverable names a broken reference",
        not broken_report.ok
        and any("reference" in problem for problem in broken_report.problems),
        broken_report.summary,
    )

    cases = {
        "an unknown storey": {**SPEC, "walls": [{**SPEC["walls"][0], "storey": "Level 9"}]},
        "a two-point outline": {**SPEC, "spaces": [{**SPEC["spaces"][0], "outline": [[0, 0], [1, 1]]}]},
        "a zero-length wall": {**SPEC, "walls": [{**SPEC["walls"][0], "x1": 0, "y1": 0}]},
        "a zero thickness": {**SPEC, "slabs": [{**SPEC["slabs"][0], "thickness": 0}]},
        "a duplicate storey": {**SPEC, "storeys": SPEC["storeys"] * 2},
        "a non-object element": {**SPEC, "columns": ["C1"]},
    }
    for label, spec in cases.items():
        check(f"refuses {label}", bool(refusal(spec)), "accepted it")

    class FakeSession:
        """Keeps the bytes a tool writes."""

        def __init__(self) -> None:
            self.written: dict[str, bytes] = {}

        async def write_file(self, path: str, data, append: bool = False) -> int:
            self.written[path] = bytes(data)
            return len(data)

    session = FakeSession()
    box = Toolbox(
        session,
        Manifest("task", "/app"),
        Config(
            model="test",
            effort=None,
            max_output_tokens=1000,
            context_tokens=1000,
            result_chars=1000,
            vision=False,
            verify_rounds=0,
        ),
    )
    made = asyncio.run(
        box.call(
            "make_file",
            {"path": "/app/files/model.ifc", "format": "ifc", "spec": SPEC},
        )
    )
    packed = session.written.get("/app/files/model.ifc", b"")
    check("make_file writes the model", "wrote" in made.text, made.text)
    check("the written file is the model", packed == data)

    if ifcopenshell is None:
        print("SKIP  ifcopenshell is not installed here; CI opens the file")
    else:
        with tempfile.NamedTemporaryFile(
            "wb", suffix=".ifc", delete=False
        ) as handle:
            handle.write(data)
            path = handle.name
        try:
            model = ifcopenshell.open(path)
            check("ifcopenshell opens the model", model.schema == "IFC4")
            check(
                "ifcopenshell sees the spaces",
                [space.Name for space in model.by_type("IfcSpace")]
                == ["Hall 1", "Hall 2"],
                str([space.Name for space in model.by_type("IfcSpace")]),
            )
            space = [s for s in model.by_type("IfcSpace") if s.Name == "Hall 1"][0]
            areas = [
                prop.NominalValue
                for relation in space.IsDefinedBy
                for prop in relation.RelatingPropertyDefinition.HasProperties
                if prop.Name == "GrossPlannedArea"
            ]
            value = float(areas[0].wrappedValue) if areas else 0.0
            check(
                "the space carries its gross area",
                bool(areas) and abs(value - 2204.0) < 1e-6,
                str(areas),
            )
            logger = ifc_validate.json_logger()
            ifc_validate.validate(model, logger)
            check(
                "the schema validation finds no issue",
                len(logger.statements) == 0,
                str(logger.statements[:2]),
            )
            try:
                import ifcopenshell.geom as ifc_geom

                settings = ifc_geom.settings()
                settings.set("use-world-coords", True)
                roof = [s for s in model.by_type("IfcSlab") if s.Name == "Roof deck"][0]
                shape = ifc_geom.create_shape(settings, roof)
                zs = shape.geometry.verts[2::3]
                check(
                    "the roof slab sits on its storey",
                    abs(min(zs) - 6.0) < 1e-3 and abs(max(zs) - 6.2) < 1e-3,
                    f"z {min(zs):.3f} to {max(zs):.3f}",
                )
            except Exception as exc:  # noqa: BLE001 - geometry needs the OCC build
                print(f"SKIP  geometry check: {type(exc).__name__}: {exc}")
        finally:
            os.unlink(path)

    if failures:
        print(f"{len(failures)} check(s) failed: {failures}")
        return 1
    print("ok")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
