"""Draws docs/figures/architecture.png, Figure 1 of the writeup.

Run from the repository root:

    .venv/Scripts/python.exe docs/figures/architecture.py
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 1600, 980
INK = "#111827"
MUTED = "#4b5563"
LINE = "#94a3b8"
BLUE = "#e8f0fe"
BLUE_LINE = "#3b6fd4"
GREEN = "#e7f5ec"
GREEN_LINE = "#2f855a"
AMBER = "#fff4e0"
AMBER_LINE = "#b7791f"
GRAY = "#f3f4f6"
GRAY_LINE = "#6b7280"


def font(size: int, bold: bool = False) -> ImageFont.FreeTypeFont:
    names = ("segoeuib.ttf", "arialbd.ttf") if bold else ("segoeui.ttf", "arial.ttf")
    for name in names:
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    return ImageFont.load_default(size)


F_TITLE = font(38, True)
F_SUB = font(19)
F_H = font(22, True)
F_B = font(17)
F_S = font(15)
F_XS = font(14)


def box(draw, xy, title, lines, fill, edge, body=F_B, step=25) -> None:
    x0, y0, x1, y1 = xy
    draw.rounded_rectangle(xy, radius=14, fill=fill, outline=edge, width=3)
    draw.text((x0 + 18, y0 + 14), title, font=F_H, fill=INK)
    y = y0 + 14 + 30
    for line in lines:
        draw.text((x0 + 18, y), line, font=body, fill=MUTED)
        y += step


def arrow(draw, start, end, label="", color=LINE) -> None:
    draw.line([start, end], fill=color, width=3)
    angle = math.atan2(end[1] - start[1], end[0] - start[0])
    size = 15
    for side in (0.45, -0.45):
        draw.line(
            [
                end,
                (
                    end[0] - size * math.cos(angle - side),
                    end[1] - size * math.sin(angle - side),
                ),
            ],
            fill=color,
            width=3,
        )
    if label:
        mid_x, mid_y = (start[0] + end[0]) / 2, (start[1] + end[1]) / 2
        width = draw.textlength(label, font=F_S)
        draw.rectangle(
            [mid_x - width / 2 - 6, mid_y - 13, mid_x + width / 2 + 6, mid_y + 13],
            fill="white",
        )
        draw.text((mid_x - width / 2, mid_y - 9), label, font=F_S, fill=MUTED)


def main() -> None:
    image = Image.new("RGB", (W, H), "white")
    draw = ImageDraw.Draw(image)

    draw.text((60, 36), "Keystone: one task, five stages, one model", font=F_TITLE, fill=INK)
    draw.text(
        (60, 88),
        "The harness runs in the serve container. It parses and builds documents there;"
        " the task container only runs commands.",
        font=F_SUB,
        fill=MUTED,
    )

    box(
        draw,
        (60, 150, 460, 310),
        "Build container (once)",
        ["debian:bookworm + uv + Node 22", "install runs with internet", "keeps only /opt/harness"],
        GRAY,
        GRAY_LINE,
    )
    arrow(draw, (460, 230), (556, 230), "/opt/harness")

    box(
        draw,
        (560, 150, 1160, 490),
        "Serve container (one per task)",
        [
            "WebSocket server on 0.0.0.0:$PORT",
            "2 CPU, 4 GB, read-only root",
            "one model: google-cloud/claude-opus-5-5",
            "",
            "survey -> plan -> build -> verify -> repair -> seal",
            "tools: bash, files, search, extract, make, MCP, notebook",
            "documents parsed and built in this container",
        ],
        BLUE,
        BLUE_LINE,
        step=27,
    )
    arrow(draw, (1160, 230), (1286, 230), "exec / files")

    box(
        draw,
        (1290, 150, 1540, 310),
        "Task container",
        ["offline", "bash, files, MCP", "the task's own tools"],
        GREEN,
        GREEN_LINE,
    )
    arrow(draw, (1160, 420), (1286, 420), "TLS only")
    box(
        draw,
        (1290, 350, 1540, 490),
        "Model gateway",
        ["egress proxy", "no other host", "no hosted tools"],
        AMBER,
        AMBER_LINE,
    )

    draw.text(
        (60, 540),
        "Inside the serve container: each stage has a deadline from limits.agent_timeout_sec",
        font=F_H,
        fill=INK,
    )

    stages = [
        ("1  Survey", ["file tree, tools,", "modules (no model)"]),
        ("2  Plan", ["deliverables,", "method, risks"]),
        ("3  Build", ["write early,", "then improve"]),
        ("4  Verify", ["fresh context,", "read-only tools"]),
        ("5  Repair", ["fix the", "named gaps"]),
        ("6  Seal", ["summary lists", "every file"]),
    ]
    x = 80
    for index, (title, lines) in enumerate(stages):
        box(draw, (x, 590, x + 220, 720), title, lines, BLUE, BLUE_LINE, body=F_XS, step=22)
        if index < len(stages) - 1:
            arrow(draw, (x + 220, 655), (x + 240, 655))
        x += 244

    box(
        draw,
        (80, 780, 1520, 930),
        "Protocol boundary",
        [
            "task -> exec / read_file / write_file / http -> result",
            "log, usage, done (final message and file list)",
            "cancel -> last summary; files already on disk stay gradable",
        ],
        GRAY,
        GRAY_LINE,
        step=28,
    )

    out = Path(__file__).with_name("architecture.png")
    image.save(out)
    print(f"wrote {out}")


if __name__ == "__main__":
    main()
