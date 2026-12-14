"""Draw the T.I.M. icon: an amber check-engine lamp on the shop-floor charcoal."""

from __future__ import annotations

import argparse
from pathlib import Path

from PIL import Image, ImageChops, ImageDraw, ImageFilter

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "app" / "static" / "icons"

BG = (11, 13, 16, 255)
LENS = (18, 22, 28, 255)
AMBER = (255, 176, 0, 255)
AMBER_CORE = (255, 214, 102, 255)


def _engine_mask(size: int) -> Image.Image:
    """Filled malfunction-indicator silhouette, later stroked into the lamp outline."""
    mask = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(mask)
    ox = size * 0.18
    oy = size * 0.17
    unit = size * 0.64 / 32

    def block(x: float, y: float, w: float, h: float) -> None:
        draw.rectangle(
            (ox + x * unit, oy + y * unit, ox + (x + w) * unit, oy + (y + h) * unit),
            fill=255,
        )

    # Side-view engine: intake tab, two head stacks, block, exhaust tab, mounts.
    block(4, 11, 24, 10)
    block(4, 8, 3, 8)
    block(25, 8, 3, 8)
    block(9, 4, 3, 9)
    block(20, 4, 3, 9)
    block(12, 8, 8, 4)
    block(8, 21, 3, 4)
    block(21, 21, 3, 4)
    return mask


def render(size: int) -> Image.Image:
    image = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    radius = int(size * 0.22)
    draw.rounded_rectangle((0, 0, size - 1, size - 1), radius=radius, fill=BG)

    inset = int(size * 0.09)
    draw.ellipse((inset, inset, size - 1 - inset, size - 1 - inset), fill=LENS)

    filled = _engine_mask(size)
    stroke = max(3, size // 26)
    if stroke % 2 == 0:
        stroke += 1
    outline = ImageChops.subtract(filled, filled.filter(ImageFilter.MinFilter(stroke)))
    # Inner chamber, the cutout that keeps the mark from reading as a solid car.
    chamber = Image.new("L", (size, size), 0)
    cd = ImageDraw.Draw(chamber)
    ox = size * 0.18
    oy = size * 0.17
    unit = size * 0.64 / 32
    cd.rounded_rectangle(
        (ox + 11 * unit, oy + 13.2 * unit, ox + 21 * unit, oy + 18.2 * unit),
        radius=max(1, unit * 0.45),
        fill=255,
    )
    chamber_stroke = max(3, stroke - 2)
    if chamber_stroke % 2 == 0:
        chamber_stroke += 1
    chamber_line = ImageChops.subtract(chamber, chamber.filter(ImageFilter.MinFilter(chamber_stroke)))
    outline = ImageChops.lighter(outline, chamber_line)

    blur = outline.filter(ImageFilter.GaussianBlur(radius=max(1.0, size * 0.012)))
    glow = Image.new("RGBA", (size, size), (255, 140, 0, 0))
    glow.putalpha(blur.point(lambda p: min(255, int(p * 0.95))))
    image.alpha_composite(glow)

    lamp = Image.new("RGBA", (size, size), AMBER_CORE)
    lamp.putalpha(outline)
    image.alpha_composite(lamp)
    body = Image.new("RGBA", (size, size), AMBER)
    body.putalpha(outline.point(lambda p: int(p * 0.92)))
    image.alpha_composite(body)

    ring = ImageDraw.Draw(image)
    ring.ellipse(
        (inset, inset, size - 1 - inset, size - 1 - inset),
        outline=(255, 176, 0, 170),
        width=max(2, size // 72),
    )
    return image


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Draw the T.I.M. check-engine lamp icon.")
    parser.add_argument(
        "--ico",
        type=Path,
        help="Write only the shortcut icon to this path. The page icons are left alone.",
    )
    args = parser.parse_args(argv)

    master = render(1024)
    if args.ico is None:
        OUT.mkdir(parents=True, exist_ok=True)
        for name, size in (("icon-512.png", 512), ("icon-192.png", 192)):
            master.resize((size, size), Image.Resampling.LANCZOS).save(OUT / name)
            print(OUT / name)
        ico = OUT / "tim.ico"
    else:
        ico = args.ico
    ico.parent.mkdir(parents=True, exist_ok=True)
    icon = master.resize((256, 256), Image.Resampling.LANCZOS)
    icon.save(ico, sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)])
    print(ico)


if __name__ == "__main__":
    main()
