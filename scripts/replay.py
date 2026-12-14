#!/usr/bin/env python3
"""Replays an exported task trajectory as a readable timeline.

The competition kit writes `artifacts/<task>/trajectory.json` for some tasks.
The writeup needs one task traced step by step, and a raw JSON file is hard to
read. This script prints the steps, the tool calls, and the tool results in
order, so the trace can be quoted.

    python scripts/replay.py artifacts/<task>/trajectory.json
    python scripts/replay.py artifacts/*/trajectory.json --limit 4000
    python scripts/replay.py artifacts/<task>/trajectory.json --json

The reader is tolerant of schema drift. A tool call may be
`{"name", "arguments"}` or the OpenAI shape `{"function": {"name",
"arguments"}}`; arguments may be a JSON string or a dict; text may be a string
or a list of blocks. A missing key prints as `-`, and a step that cannot be
read prints as `(unreadable step N)` instead of stopping the run.

Exit 0 on success, 1 when a file cannot be read or has no steps, 2 on a usage
error.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

# Default caps, in characters. `--full` removes them.
TEXT_LIMIT = 1500
ARGS_LIMIT = 300
RESULT_LIMIT = 1200
# Keys that name the step list, in order of preference.
STEP_KEYS = ("steps", "trajectory", "messages", "events")
# Keys that hold the tool results of one step.
RESULT_KEYS = ("tool_results", "results", "outputs", "tool_outputs")


def load(path: Path) -> Any:
    """Reads one trajectory file and returns its JSON value.

    Raises:
      OSError: the file cannot be read.
      ValueError: the file is not valid JSON.
    """
    return json.loads(path.read_text(encoding="utf-8"))


def steps_of(data: Any) -> list[Any]:
    """Returns the step list of a trajectory, or an empty list.

    Accepts a bare list, a dict with a known step key, or a dict that holds a
    step list one level down (the kit has moved this key before).
    """
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return []
    for key in STEP_KEYS:
        value = data.get(key)
        if isinstance(value, list) and value:
            return value
    for value in data.values():
        if isinstance(value, dict):
            found = steps_of(value)
            if found:
                return found
    return []


def _text(content: Any) -> str:
    """Turns a message content value into plain text.

    A string is used as it is. A list of blocks joins the `text` fields. Any
    other value prints as `-`.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and isinstance(block.get("text"), str):
                parts.append(block["text"])
        return "\n".join(parts) if parts else "-"
    if isinstance(content, dict) and isinstance(content.get("text"), str):
        return content["text"]
    return "-"


def _clip(text: str, limit: int, full: bool, stats: dict[str, int] | None) -> str:
    """Caps one block of text and adds the cut count to `stats`."""
    if full or limit <= 0 or len(text) <= limit:
        return text
    cut = len(text) - limit
    if stats is not None:
        stats["clipped"] = stats.get("clipped", 0) + cut
    return text[:limit] + f"\n[... {cut} characters cut (truncated)]"


def _calls(step: Any) -> list[tuple[str, str]]:
    """Returns `(name, arguments)` for every tool call in one step."""
    if not isinstance(step, dict):
        return []
    raw = step.get("tool_calls") or step.get("calls")
    if not isinstance(raw, list):
        return []
    calls: list[tuple[str, str]] = []
    for entry in raw:
        if not isinstance(entry, dict):
            calls.append(("-", "-"))
            continue
        function = entry.get("function")
        if isinstance(function, dict):
            name = function.get("name")
            arguments = function.get("arguments")
        else:
            name = entry.get("name") or entry.get("tool")
            arguments = entry.get("arguments")
            if arguments is None:
                arguments = entry.get("args")
        if isinstance(arguments, (dict, list)):
            try:
                arguments = json.dumps(arguments, ensure_ascii=False, sort_keys=True)
            except (TypeError, ValueError):
                arguments = str(arguments)
        calls.append((str(name or "-"), "-" if arguments is None else str(arguments)))
    return calls


def _results(step: Any) -> list[tuple[str, str]]:
    """Returns `(name, output)` for every tool result in one step."""
    if not isinstance(step, dict):
        return []
    found: list[tuple[str, str]] = []
    if str(step.get("role") or step.get("type") or "").lower() == "tool":
        found.append((str(step.get("name") or step.get("tool") or "tool"), _text(step.get("content"))))
    raw = next((step[key] for key in RESULT_KEYS if step.get(key) is not None), None)
    if isinstance(raw, dict):
        raw = [raw]
    if isinstance(raw, list):
        for entry in raw:
            if isinstance(entry, str):
                found.append(("tool", entry))
            elif isinstance(entry, dict):
                output = entry.get("output")
                if output is None:
                    output = entry.get("content")
                if output is None:
                    output = entry.get("result")
                found.append(
                    (
                        str(entry.get("name") or entry.get("tool") or "tool"),
                        _text(output) if not isinstance(output, str) else output,
                    )
                )
    return found


def _first_line(text: str) -> str:
    """Returns the first non-empty line of a block of text."""
    for line in text.splitlines():
        if line.strip():
            return line.strip()
    return "(no output)"


def render(
    steps: list[Any],
    limit: int = TEXT_LIMIT,
    full: bool = False,
    stats: dict[str, int] | None = None,
) -> str:
    """Renders the steps as a readable Markdown timeline.

    Args:
      steps: The step list from `steps_of`.
      limit: Character cap for the text of a step. `--full` ignores it.
      full: Keep every character.
      stats: Optional counter; `stats["clipped"]` sums the cut characters.
    """
    lines: list[str] = []
    for index, step in enumerate(steps, start=1):
        if not isinstance(step, dict):
            lines.append(f"## step {index} · (unreadable step {index})")
            lines.append("")
            continue
        role = str(step.get("role") or step.get("type") or "-")
        lines.append(f"## step {index} · {role}")
        lines.append(_clip(_text(step.get("content")), limit, full, stats))
        for name, arguments in _calls(step):
            shown = _clip(arguments, min(ARGS_LIMIT, limit), full, stats)
            lines.append(f"- call {name} {shown}")
        for name, output in _results(step):
            shown = _clip(output, min(RESULT_LIMIT, limit), full, stats)
            lines.append(f"### result · {name}: {_first_line(shown)}")
            if shown.strip() and shown.strip() != _first_line(shown):
                lines.append(shown)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def summary(steps: list[Any], stats: dict[str, int] | None = None) -> dict[str, Any]:
    """Counts the steps, the roles, the tool calls, and the clipped characters."""
    roles: dict[str, int] = {}
    tools: dict[str, int] = {}
    for step in steps:
        if not isinstance(step, dict):
            roles["unreadable"] = roles.get("unreadable", 0) + 1
            continue
        role = str(step.get("role") or step.get("type") or "unknown")
        roles[role] = roles.get(role, 0) + 1
        for name, _ in _calls(step):
            tools[name] = tools.get(name, 0) + 1
    return {
        "steps": len(steps),
        "roles": roles,
        "tools": tools,
        "clipped_characters": (stats or {}).get("clipped", 0),
    }


def main(argv: list[str] | None = None) -> int:
    """Runs the replay and returns a process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path, help="trajectory.json files")
    parser.add_argument(
        "--limit",
        type=int,
        default=TEXT_LIMIT,
        help=f"characters kept per step (default {TEXT_LIMIT})",
    )
    parser.add_argument("--full", action="store_true", help="keep every character")
    parser.add_argument("--json", action="store_true", help="print a summary object")
    args = parser.parse_args(argv)
    if args.limit < 1:
        parser.error("--limit must be 1 or more")

    reports: list[dict[str, Any]] = []
    timelines: list[str] = []
    for path in args.files:
        try:
            data = load(path)
        except (OSError, ValueError) as exc:
            print(f"cannot read {path}: {exc}", file=sys.stderr)
            return 1
        steps = steps_of(data)
        if not steps:
            print(f"no steps in {path}", file=sys.stderr)
            return 1
        stats: dict[str, int] = {}
        timelines.append(f"# {path}\n\n" + render(steps, args.limit, args.full, stats))
        report = summary(steps, stats)
        report["path"] = str(path)
        reports.append(report)

    if args.json:
        payload: Any = reports[0] if len(reports) == 1 else reports
        print(json.dumps(payload, indent=2))
        return 0
    print("\n".join(timelines), end="")
    clipped = sum(report["clipped_characters"] for report in reports)
    if clipped and not args.full:
        print(f"[{clipped:,} characters cut; use --full to keep them]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
