#!/usr/bin/env python3
"""Draws the two writeup figures that need a dev run.

    .venv/bin/python scripts/plot_run.py runs/tune-20270101-1200 \\
        --artifacts artifacts --out-dir docs/figures

Figure 2 plots each task's score against its tokens (input plus output).
Figure 3 counts the failure classes that `scripts/analyze_run.py` names.

Both figures are PNG files drawn with Pillow, so the script needs no
matplotlib. Every number comes from the run; nothing is hard-coded.
Exit 1 when the run folder or its `results.json` cannot be read.
"""

from __future__ import annotations

import argparse
import sys
from collections import Counter
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent))

import analyze_run  # noqa: E402  (same folder; the reader owns the schema)

CANVAS = (1200, 750)
# Plot area: left, top, right, bottom. Room for the title, both axes and the
# tick labels.
BOX = (110, 110, 1140, 660)
INK = (32, 32, 32)
GRID = (222, 222, 222)
BAR = (60, 96, 160)
POINT = (176, 64, 48)
NOTE = (120, 120, 120)


def _font(size: int) -> ImageFont.ImageFont:
    """Returns a font at `size`, or Pillow's fixed default when it cannot."""
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # Pillow before 10.1 has no size argument
        return ImageFont.load_default()


def _text(draw: ImageDraw.ImageDraw, xy: tuple[int, int], text: str, size: int = 16) -> None:
    """Draws one line of text with its top-left corner at `xy`."""
    draw.text(xy, text, fill=INK, font=_font(size))


def _axes(
    draw: ImageDraw.ImageDraw,
    title: str,
    x_label: str,
    y_label: str,
) -> None:
    """Draws the frame, the title, and both axis labels for one figure."""
    left, top, right, bottom = BOX
    _text(draw, (left, 40), title, 26)
    draw.line([(left, top), (left, bottom)], fill=INK, width=2)
    draw.line([(left, bottom), (right, bottom)], fill=INK, width=2)
    _text(draw, ((left + right) // 2 - 8 * len(x_label), bottom + 60), x_label, 16)
    draw.text((12, top), y_label, fill=INK, font=_font(16))


def _save(image: Image.Image, path: Path) -> Path:
    """Writes a PNG and returns its path; the folder is created if it is absent."""
    path.parent.mkdir(parents=True, exist_ok=True)
    image.save(path, format="PNG")
    return path


def _tokens(row: analyze_run.Row) -> int:
    """Returns the task's total tokens, or 0 when the run did not report them."""
    return max(0, int(row.input_tokens or 0)) + max(0, int(row.output_tokens or 0))


def _points(rows: list[analyze_run.Row]) -> list[tuple[analyze_run.Row, int]]:
    """Returns the measured rows that report tokens, with their token total."""
    out: list[tuple[analyze_run.Row, int]] = []
    for row in rows:
        if not row.measured or row.score is None:
            continue
        total = _tokens(row)
        if total <= 0:
            continue
        out.append((row, total))
    return out


def scatter_png(rows: list[analyze_run.Row], path: Path) -> Path:
    """Draws Figure 2: score against tokens, one point per measured task."""
    image = Image.new("RGB", CANVAS, "white")
    draw = ImageDraw.Draw(image)
    _axes(draw, "Score against tokens", "tokens (input + output)", "score")
    left, top, right, bottom = BOX

    points = _points(rows)
    for step in range(5):
        value = step / 4
        y = int(bottom - value * (bottom - top))
        draw.line([(left, y), (right, y)], fill=GRID, width=1)
        draw.text((left - 58, y - 8), f"{value:.2f}", fill=INK, font=_font(14))

    if not points:
        draw.text(
            ((left + right) // 2 - 130, (top + bottom) // 2),
            "no token usage in this run",
            fill=NOTE,
            font=_font(18),
        )
        return _save(image, path)

    peak = max(total for _, total in points)
    for step in range(5):
        value = peak * step / 4
        x = int(left + (right - left) * step / 4)
        draw.line([(x, top), (x, bottom)], fill=GRID, width=1)
        label = f"{value:,.0f}"
        draw.text((x - 7 * len(label), bottom + 24), label, fill=INK, font=_font(14))

    plotted = []
    for row, total in points:
        x = int(left + (right - left) * (total / peak if peak else 0))
        y = int(bottom - float(row.score or 0) * (bottom - top))
        draw.ellipse([(x - 6, y - 6), (x + 6, y + 6)], fill=POINT)
        plotted.append((row, total, x, y))

    # Only the best and the worst point carry a label, so the figure stays
    # readable on a full dev set.
    best = max(plotted, key=lambda item: (item[0].score or 0, -item[1]))
    worst = min(plotted, key=lambda item: (item[0].score or 0, item[1]))
    for row, _total, x, y in {id(best): best, id(worst): worst}.values():
        label = row.task
        width = int(draw.textlength(label, font=_font(14)))
        tx = min(max(left + 4, x - width // 2), right - width - 4)
        ty = y - 26 if y - 26 > top else y + 12
        draw.text((tx, ty), label, fill=INK, font=_font(14))

    return _save(image, path)


def bar_counts(rows: list[analyze_run.Row]) -> list[tuple[str, int]]:
    """Returns the failure classes of a run, most common first."""
    counts = Counter(row.failure for row in rows)
    return sorted(counts.items(), key=lambda item: (-item[1], item[0]))


def bars_png(rows: list[analyze_run.Row], path: Path) -> Path:
    """Draws Figure 3: the failure classes of the run as horizontal bars."""
    image = Image.new("RGB", CANVAS, "white")
    draw = ImageDraw.Draw(image)
    _axes(draw, f"Failure classes over {len(rows)} tasks", "tasks", "")
    left, top, right, bottom = BOX

    counts = bar_counts(rows)[:10]
    if not counts:
        draw.text((left + 20, top + 20), "no tasks in this run", fill=NOTE, font=_font(18))
        return _save(image, path)

    peak = max(count for _, count in counts) or 1
    slot = (bottom - top) / len(counts)
    thickness = max(18, min(72, int(slot * 0.55)))
    for index, (name, count) in enumerate(counts):
        y = int(top + index * slot + (slot - thickness) / 2)
        draw.text((16, y + thickness // 2 - 8), name, fill=INK, font=_font(14))
        width = int((right - left - 90) * count / peak)
        draw.rectangle([(left, y), (left + width, y + thickness)], fill=BAR)
        draw.text(
            (left + width + 10, y + thickness // 2 - 8),
            str(count),
            fill=INK,
            font=_font(14),
        )
    ticks = min(peak, 12)
    for step in range(ticks + 1):
        value = peak * step / ticks if ticks else 0
        x = int(left + (right - left - 90) * step / ticks) if ticks else left
        label = f"{value:.0f}"
        draw.text((x - 4 * len(label), bottom + 24), label, fill=INK, font=_font(14))

    return _save(image, path)


def main(argv: list[str] | None = None) -> int:
    """Reads one run and writes both figures; returns a process exit status."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run", type=Path, help="run folder holding results.json")
    parser.add_argument(
        "--artifacts",
        type=Path,
        default=None,
        help="exported artifacts folder (default: artifacts next to the run)",
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=Path("docs") / "figures",
        help="folder for the two PNG files (default: docs/figures)",
    )
    args = parser.parse_args(argv)

    if not args.run.is_dir():
        print(f"no run folder: {args.run}", file=sys.stderr)
        return 1
    if not (args.run / "results.json").is_file():
        print(f"no results.json in: {args.run}", file=sys.stderr)
        return 1
    artifacts = args.artifacts
    if artifacts is None:
        for candidate in (args.run.parent / "artifacts", Path("artifacts")):
            if candidate.is_dir():
                artifacts = candidate
                break
    try:
        rows = analyze_run.collect(args.run, artifacts)
    except (OSError, ValueError) as exc:
        print(f"cannot read {args.run / 'results.json'}: {exc}", file=sys.stderr)
        return 1

    for path in (
        scatter_png(rows, args.out_dir / "score_vs_cost.png"),
        bars_png(rows, args.out_dir / "failure_breakdown.png"),
    ):
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
