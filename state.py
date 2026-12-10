"""Run state: deliverable tracking, the notebook, and phase budgets."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

# File extensions a grader reads directly. Used only to spot deliverable paths in
# the task text; nothing here is task-specific.
DELIVERABLE_EXT = (
    "md|txt|csv|tsv|json|jsonl|yaml|yml|xlsx|xls|docx|pdf|ifc|ifczip|dxf|dwg|dwf|"
    "py|ipynb|html|xml|svg|png|jpg|jpeg|step|stp|iges|igs|zip|rvt|dynamo|gscript|js|ts"
)
PATH_RE = re.compile(
    rf"(?<![\w:/.-])((?:[\w@%+=(),\[\]-]+/)*[\w@%+=(),\[\]-]+\.(?:{DELIVERABLE_EXT}))\b",
    re.IGNORECASE,
)
SKIP_PREFIX = ("http://", "https://", "www.", "git@")
SKIP_NAMES = {"e.g.md", "i.e.md"}
# A folder a grader may read whole, such as /app/files/ or /filesystem/.
FOLDER_RE = re.compile(r"(?<![\w:/.-])((?:/[\w@%+=(),\[\]-]+){1,6}/)")
SKIP_FOLDERS = {"/dev/", "/proc/", "/sys/"}


@dataclass
class Manifest:
    """Tracks deliverables the harness knows about, plus facts worth keeping."""

    instruction: str
    workdir: str
    candidates: list[str] = field(default_factory=list)
    folders: list[str] = field(default_factory=list)
    existing: set[str] = field(default_factory=set)
    written: dict[str, int] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        seen: set[str] = set()
        for match in PATH_RE.finditer(self.instruction):
            path = match.group(1).rstrip(".,;:)]}")
            if path.lower() in SKIP_NAMES or path.startswith(SKIP_PREFIX):
                continue
            if len(path) > 180 or path.count("/") > 6:
                continue
            key = path.lower()
            if key in seen:
                continue
            seen.add(key)
            self.candidates.append(path)
            if len(self.candidates) >= 12:
                break
        for match in FOLDER_RE.finditer(self.instruction):
            path = match.group(1)
            before = self.instruction[max(0, match.start() - 60) : match.start()]
            if "://" in before or path in SKIP_FOLDERS or len(path) > 120:
                continue
            key = path.lower()
            if key in seen:
                continue
            seen.add(key)
            self.folders.append(path)
            if len(self.folders) >= 8:
                break

    def paths(self) -> list[str]:
        """Returns every path the task names: files first, then folders."""
        return [*self.candidates, *self.folders]

    def record(self, path: str, size: int) -> None:
        """Records a successful write, keyed by the path the model used."""
        self.written[path] = int(size)

    def adopt(self, found: dict[str, int]) -> None:
        """Adds files that exist on disk but were never written through a tool."""
        for path, size in found.items():
            self.written.setdefault(path, int(size))

    def note(self, text: str) -> None:
        self.notes.append(text.strip()[:2000])
        del self.notes[:-40]

    def candidates_text(self) -> str:
        return "\n".join(
            f"- {path}" + (" (already exists: treat as an input)" if path in self.existing else "")
            for path in self.candidates
        )

    def files_text(self) -> str:
        """Lists written files with sizes and whether they sit where the task asked."""
        if not self.written:
            return "(no file was written yet)"
        lines = []
        for path in sorted(self.written):
            lines.append(f"- {path} ({self.written[path]:,} bytes)")
        expected = [
            c
            for c in self.candidates
            if c not in self.existing
            and not any(c.endswith(w) or w.endswith(c) for w in self.written)
        ]
        if expected:
            lines.append(
                "- not written yet: " + ", ".join(expected[:8])
            )
        return "\n".join(lines)

    def notes_text(self) -> str:
        return "\n".join(f"- {note}" for note in self.notes[-20:])


@dataclass
class Phase:
    """Absolute deadline for one phase, derived from the task's own time limit."""

    start: float
    end: float

    def left(self) -> float:
        return self.end - time.monotonic()


def phases(horizon: float, start: float) -> dict[str, Phase]:
    """Splits the task horizon into plan, build, verify, repair, and seal.

    The shares come from how long each phase earns its keep on long engineering
    tasks: a short survey, most of the time on building, then review and repair.
    Short tasks skip the separate plan phase and keep a larger repair margin.
    """
    if horizon >= 4 * 3600:
        plan_share, build_share, verify_share = 0.07, 0.80, 0.88
    elif horizon >= 1.5 * 3600:
        plan_share, build_share, verify_share = 0.09, 0.78, 0.87
    elif horizon >= 1800:
        plan_share, build_share, verify_share = 0.11, 0.74, 0.86
    else:
        plan_share, build_share, verify_share = 0.0, 0.70, 0.85

    plan_end = start + plan_share * horizon
    build_end = start + build_share * horizon
    verify_end = start + verify_share * horizon
    seal_start = max(verify_end, start + horizon - 180)
    return {
        "plan": Phase(start, plan_end),
        "build": Phase(plan_end, build_end),
        "verify": Phase(build_end, verify_end),
        "repair": Phase(verify_end, seal_start),
        "seal": Phase(seal_start, start + horizon),
    }
