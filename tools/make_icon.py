"""Build the transparent app icon (PNG + multi-size ICO) from assets/icon-source.png.

The source logo is a single flat colour on a white background. Each pixel is
treated as a blend  pixel = a * logo_colour + (1 - a) * white  and the alpha
`a` is recovered per pixel, which gives clean anti-aliased edges with no white
fringe (a plain "remove white" threshold would leave a halo).

Usage:  python tools/make_icon.py
"""
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "assets" / "icon-source.png"
OUT_PNG = ROOT / "assets" / "icon.png"
OUT_ICO = ROOT / "assets" / "icon.ico"

LOGO = (19, 223, 168)  # dominant logo colour (#13DFA8)
BG = (255, 255, 255)


def clear_background(img: Image.Image) -> Image.Image:
    rgb = img.convert("RGB")
    w, h = rgb.size
    src = rgb.load()
    out = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    dst = out.load()
    span = sum(b - l for b, l in zip(BG, LOGO))
    for y in range(h):
        for x in range(w):
            p = src[x, y]
            a = sum(b - c for b, c in zip(BG, p)) / span
            a = max(0.0, min(1.0, a))
            if a > 0.0:
                dst[x, y] = (*LOGO, round(a * 255))
    return out


def square_crop(img: Image.Image, margin: float = 0.06) -> Image.Image:
    bbox = img.getchannel("A").point(lambda v: 255 if v > 6 else 0).getbbox()
    img = img.crop(bbox)
    side = int(max(img.size) * (1 + 2 * margin))
    canvas = Image.new("RGBA", (side, side), (0, 0, 0, 0))
    canvas.paste(img, ((side - img.width) // 2, (side - img.height) // 2), img)
    return canvas


def main() -> None:
    icon = square_crop(clear_background(Image.open(SRC)))
    icon = icon.resize((512, 512), Image.LANCZOS)
    icon.save(OUT_PNG, optimize=True)
    sizes = [(s, s) for s in (16, 20, 24, 32, 40, 48, 64, 96, 128, 256)]
    icon.save(OUT_ICO, sizes=sizes)
    print(f"wrote {OUT_PNG.name} and {OUT_ICO.name}")


if __name__ == "__main__":
    main()
