"""Classifies what a PLE task hands over and what its grader reads.

A task comes in one of two shapes. A `checks` task reads one named file, often a
zip, a script, or a model, and tests its contents. A `rubric` task reads a whole
folder and the closing message, and a judge scores the engineering story. The
shape changes what the harness must protect: the exact file, or the folder and
the memo.

The classifier uses only the task text and the paths that `state.Manifest`
already found. A path ending in `/` is a folder; any other path with an
extension is a file; a task with no path that asks for a memo, report, letter,
response, review, or narrative is a rubric task. Nothing here is task-specific.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Sequence

# Nouns that mark a task whose answer is prose, not a data file.
PROSE_WORDS = ("memo", "report", "letter", "response", "review", "narrative")
# Extensions whose content a judge may also read as prose.
PROSE_EXT = (".docx", ".pdf", ".md", ".txt")


@dataclasses.dataclass(frozen=True)
class Shape:
    """What a task hands over, and what the grader reads."""

    kind: str
    folder_paths: tuple[str, ...] = ()
    file_paths: tuple[str, ...] = ()
    final_message: bool = False
    reasons: tuple[str, ...] = ()

    @property
    def rubric(self) -> bool:
        """True when a judge reads a folder or the closing message."""
        return self.kind == "rubric"


def _named_file(path: str) -> bool:
    """True when a path names a file with an extension, not a bare folder."""
    name = path.rstrip("/").rsplit("/", 1)[-1]
    return "." in name.lstrip(".")


def classify(instruction: str, candidates: Sequence[str]) -> Shape:
    """Returns the shape of the delivery the task asks for.

    Args:
      instruction: The task statement, as the evaluator sent it.
      candidates: Deliverable paths spotted in the text by `state.Manifest`.

    Returns:
      A `Shape` with the kind, the paths, whether the final message is graded,
      and one to three short reasons for the run log.
    """
    folders = tuple(path for path in candidates if path.endswith("/"))
    files = tuple(
        path
        for path in candidates
        if not path.endswith("/") and _named_file(path)
    )
    if folders:
        return Shape(
            kind="rubric",
            folder_paths=folders,
            file_paths=files,
            final_message=True,
            reasons=(f"folder deliverable: {folders[0]}",),
        )
    if files:
        reasons = [f"file deliverable: {files[0]}"]
        if len(files) > 1:
            reasons.append(f"{len(files)} files named")
        if any(path.lower().endswith(PROSE_EXT) for path in files):
            reasons.append("the deliverable is also read as prose")
        return Shape(
            kind="checks",
            file_paths=files,
            final_message=False,
            reasons=tuple(reasons[:3]),
        )
    text = instruction.lower()
    mentioned = [word for word in PROSE_WORDS if re.search(rf"\b{word}\b", text)]
    if mentioned:
        return Shape(
            kind="rubric",
            final_message=True,
            reasons=(f"no path; the task asks for a {mentioned[0]}",),
        )
    return Shape(
        kind="checks",
        reasons=("no deliverable path and no prose request found",),
    )
