#!/usr/bin/env python3
"""Draw the MSI wizard's artwork for each brand into artwork/<brand>/.

The WiX dialogs (UI.wxs, WixUI_Common) show two bitmaps:

- dialog.bmp, 493x312, behind the Welcome and Finish pages. WiX writes the
  text on the right, so only the left panel (164 px) carries the brand.
- banner.bmp, 493x58, across the top of the other pages. WiX writes the
  title on the left, so the mark sits at the right end.

The mark is the brand's own logo (app/branding/<brand>/logo.svg), else its
icon.ico, else the app icon (windows/app/build/appicon.png, the Noto Emoji
fish, brand/ICON-NOTICE.txt). The panel takes the brand's accent colour.
The bitmaps are 8-bit, so the package stays small. Run it after changing a
brand's logo or accent, and commit the result:

    python3 windows/shell/packaging/msi/make-artwork.py
"""

import io
import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw

HERE = Path(__file__).resolve().parent
WINDOWS = HERE.parents[2]
BRANDING = WINDOWS / "app" / "branding"
APP_ICON = WINDOWS / "app" / "build" / "appicon.png"
# The Windows accent blue, for a brand that names no accent of its own.
DEFAULT_ACCENT = "#0067c0"
DIALOG = (493, 312)
BANNER = (493, 58)
PANEL = 164


def hex_rgb(value):
    value = value.lstrip("#")
    return tuple(int(value[i:i + 2], 16) for i in (0, 2, 4))


def mix(a, b, t):
    return tuple(round(x + (y - x) * t) for x, y in zip(a, b))


def mark(brand_dir, size):
    svg = brand_dir / "logo.svg"
    ico = brand_dir / "icon.ico"
    if svg.exists():
        import cairosvg
        png = cairosvg.svg2png(url=str(svg), output_width=size * 4)
        image = Image.open(io.BytesIO(png)).convert("RGBA")
    elif ico.exists():
        image = Image.open(ico)
        image.size = max(image.info.get("sizes", [image.size]))
        image = image.convert("RGBA")
    else:
        image = Image.open(APP_ICON).convert("RGBA")
    box = image.getbbox()
    if box:
        image = image.crop(box)
    image.thumbnail((size, size), Image.LANCZOS)
    return image


def paste_centred(canvas, image, centre):
    x = round(centre[0] - image.width / 2)
    y = round(centre[1] - image.height / 2)
    canvas.alpha_composite(image, (x, y))


def dialog(accent, logo):
    canvas = Image.new("RGBA", DIALOG, (255, 255, 255, 255))
    draw = ImageDraw.Draw(canvas)
    top, bottom = mix(accent, (255, 255, 255), 0.15), mix(accent, (0, 0, 0), 0.25)
    for y in range(DIALOG[1]):
        draw.line([(0, y), (PANEL - 1, y)], fill=mix(top, bottom, y / (DIALOG[1] - 1)) + (255,))
    tile = 104
    left, upper = (PANEL - tile) // 2, 104
    # A white tile, or a dark one for a logo drawn in white (Bazzite).
    ground = mix(accent, (0, 0, 0), 0.6) if light(logo) else (255, 255, 255)
    draw.rounded_rectangle([left, upper, left + tile, upper + tile], radius=16, fill=ground + (255,))
    paste_centred(canvas, logo, (left + tile / 2, upper + tile / 2))
    return canvas


def light(image):
    """Whether the logo's opaque pixels are mostly near white."""
    data = image.convert("RGBA").tobytes()
    pixels = [data[i:i + 4] for i in range(0, len(data), 4) if data[i + 3] > 128]
    if not pixels:
        return False
    return sum(0.2126 * r + 0.7152 * g + 0.0722 * b for r, g, b, _ in pixels) / len(pixels) > 200


def banner(logo, accent):
    canvas = Image.new("RGBA", BANNER, (255, 255, 255, 255))
    if light(logo):
        draw = ImageDraw.Draw(canvas)
        x, y = BANNER[0] - 34, BANNER[1] / 2
        draw.rounded_rectangle([x - 25, y - 25, x + 25, y + 25], radius=8, fill=mix(accent, (0, 0, 0), 0.6) + (255,))
        logo = logo.copy()
        logo.thumbnail((34, 34), Image.LANCZOS)
    paste_centred(canvas, logo, (BANNER[0] - 34, BANNER[1] / 2))
    return canvas


def save(image, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    image.convert("RGB").quantize(colors=256, method=Image.MEDIANCUT).save(path, format="BMP")


def main():
    brands = sorted(d for d in BRANDING.iterdir() if (d / "brand.json").exists())
    for brand_dir in brands:
        brand = json.loads((brand_dir / "brand.json").read_text())
        accent = hex_rgb(brand.get("accent") or DEFAULT_ACCENT)
        out = HERE / "artwork" / brand_dir.name
        save(dialog(accent, mark(brand_dir, 76)), out / "dialog.bmp")
        save(banner(mark(brand_dir, 40), accent), out / "banner.bmp")
        print(f"{brand_dir.name}: {out.relative_to(WINDOWS)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
