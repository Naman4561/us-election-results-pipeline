"""Draw the dashboard's link-preview image (static/preview.png) from its own national map.

Not a pipeline command: a one-off asset builder, rerun only when the preview's wording changes.
It needs Pillow, which is not a project dependency (``python -m pip install pillow``), and a
TrueType font: Arial on Windows, DejaVu Sans elsewhere, or pass ``--font`` and ``--bold-font``.

    python scripts/make_preview_image.py
"""

import argparse
import json
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

STATIC = Path(__file__).resolve().parents[1] / "src/election_pipeline/dashboard/static"
WIDTH, HEIGHT, SCALE = 1200, 630, 2  # drawn at twice the size, then reduced, for smooth edges
INK, MUTED, ACCENT = "#1d3550", "#5e738a", "#245c94"
DEJAVU = "/usr/share/fonts/truetype/dejavu/"
FONTS = (
    ("C:/Windows/Fonts/arial.ttf", "C:/Windows/Fonts/arialbd.ttf"),
    (DEJAVU + "DejaVuSans.ttf", DEJAVU + "DejaVuSans-Bold.ttf"),
)


def rings(path):
    """The absolute M/L/Z rings of one state's SVG path."""
    for part in re.findall(r"M[^M]*", path):
        points = [tuple(map(float, xy)) for xy in re.findall(r"(-?[\d.]+),(-?[\d.]+)", part)]
        if len(points) > 2:
            yield points


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--font")
    parser.add_argument("--bold-font")
    parser.add_argument("--out", type=Path, default=STATIC / "preview.png")
    args = parser.parse_args()
    regular, bold = args.font, args.bold_font
    if not (regular and bold):
        regular, bold = next(pair for pair in FONTS if all(Path(p).exists() for p in pair))

    def font(size, heavy=False):
        return ImageFont.truetype(bold if heavy else regular, size * SCALE)

    image = Image.new("RGB", (WIDTH * SCALE, HEIGHT * SCALE), "#f6f8fb")
    draw = ImageDraw.Draw(image)

    # The map, from the same file the dashboard draws (viewBox 1200 x 720), on the right.
    plan = json.loads((STATIC / "us-map.json").read_text(encoding="utf-8"))
    box_x, box_y, box_w = 560, 120, 600
    factor = box_w / plan["viewBox"][2]
    for state in plan["states"]:
        for ring in rings(state["path"]):
            draw.polygon(
                [((box_x + x * factor) * SCALE, (box_y + y * factor) * SCALE) for x, y in ring],
                fill="#c9d6e5",
                outline="#ffffff",
                width=SCALE,
            )

    # The text, on the left.
    left = 64 * SCALE
    draw.rectangle((0, 0, WIDTH * SCALE, 10 * SCALE), fill=ACCENT)
    eyebrow = "GENERAL ELECTION · NOVEMBER 3, 2026"
    draw.text((left, 64 * SCALE), eyebrow, font=font(20, True), fill=ACCENT)
    draw.text((left, 108 * SCALE), "2026 U.S. Election", font=font(56, True), fill=INK)
    draw.text((left, 176 * SCALE), "Results", font=font(56, True), fill=INK)
    lines = (
        "All 50 states",
        "506 House, Senate and governor races",
        "From official state and county sources",
    )
    for row, line in enumerate(lines):
        y = (286 + row * 46) * SCALE
        draw.ellipse((left, y + 10 * SCALE, left + 10 * SCALE, y + 20 * SCALE), fill=ACCENT)
        draw.text((left + 26 * SCALE, y), line, font=font(26), fill=INK)
    draw.text(
        (left, 540 * SCALE),
        "Unofficial until each state certifies · No projections or race calls",
        font=font(18),
        fill=MUTED,
    )

    image.resize((WIDTH, HEIGHT), Image.LANCZOS).save(args.out, optimize=True)
    print(f"wrote {args.out}")


if __name__ == "__main__":
    main()
