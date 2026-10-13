"""Draw the Kotokasane icon (言重ね, "layered words"): two subtitle cards layered over each other,
teal behind and indigo in front carrying 言, on the app's dark background.

Writes kotokasane/assets/icon.ico + icon.png and the browser extension's icons.
Run: python tools/make_icon.py
"""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "kotokasane" / "assets"
BROWSER = ROOT / "browser" / "icons"

BG_TOP, BG_BOTTOM = (34, 38, 56), (14, 16, 22)
INDIGO, INDIGO_LIGHT = (124, 140, 255), (158, 170, 255)
TEAL = (79, 209, 197)
WHITE = (255, 255, 255)


def _font(px: int) -> ImageFont.FreeTypeFont:
    for path, index in ((r"C:\Windows\Fonts\YuGothB.ttc", 0), (r"C:\Windows\Fonts\meiryob.ttc", 0),
                        ("/System/Library/Fonts/ヒラギノ角ゴシック W6.ttc", 0)):
        try:
            return ImageFont.truetype(path, px, index=index)
        except OSError:
            continue
    return ImageFont.load_default()


def _gradient(size: int) -> Image.Image:
    g = Image.new("RGB", (1, size))
    for y in range(size):
        t = y / (size - 1)
        g.putpixel((0, y), tuple(round(a + (b - a) * t) for a, b in zip(BG_TOP, BG_BOTTOM)))
    return g.resize((size, size))


def _card(size: int, box, radius, color, angle=0.0, shadow=True) -> Image.Image:
    """A rounded card on a transparent layer, optionally rotated, with a soft drop shadow."""
    layer = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    if shadow:
        sh = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        off = size * 0.018
        ImageDraw.Draw(sh).rounded_rectangle([box[0] + off, box[1] + off * 1.6, box[2] + off, box[3] + off * 1.6],
                                             radius, fill=(0, 0, 0, 150))
        layer = Image.alpha_composite(layer, sh.filter(ImageFilter.GaussianBlur(size * 0.025)))
    ImageDraw.Draw(layer).rounded_rectangle(box, radius, fill=color)
    return layer.rotate(angle, resample=Image.Resampling.BICUBIC, center=((box[0] + box[2]) / 2, (box[1] + box[3]) / 2)) \
        if angle else layer


def draw(size: int = 1024, glyph: bool = True) -> Image.Image:
    s = size
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    mask = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, s - 1, s - 1], round(s * 0.22), fill=255)
    bg = _gradient(s).convert("RGBA")
    img.paste(bg, (0, 0), mask)

    # back card (teal), tilted, peeking out above-left
    back = (s * 0.16, s * 0.20, s * 0.76, s * 0.62)
    img = Image.alpha_composite(img, _card(s, back, s * 0.08, TEAL + (255,), angle=8, shadow=glyph))
    # front card (indigo)
    front = (s * 0.26, s * 0.36, s * 0.86, s * 0.80)
    img = Image.alpha_composite(img, _card(s, front, s * 0.08, INDIGO + (255,), angle=-3, shadow=True))
    d = ImageDraw.Draw(img)
    if glyph:
        f = _font(round(s * 0.36))
        cx, cy = (front[0] + front[2]) / 2, (front[1] + front[3]) / 2
        d.text((cx, cy + s * 0.01), "言", font=f, fill=WHITE, anchor="mm")
        # two "subtitle line" dashes on the back card, like a second language
        y = back[1] + s * 0.075
        for x0, x1 in ((0.23, 0.42), (0.46, 0.60)):
            d.rounded_rectangle([s * x0, y, s * x1, y + s * 0.035], s * 0.018, fill=(255, 255, 255, 200))
    else:
        # small sizes: one bold dash per card instead of a glyph
        d.rounded_rectangle([s * 0.40, s * 0.55, s * 0.72, s * 0.63], s * 0.04, fill=WHITE)
    return img


def main():
    ASSETS.mkdir(parents=True, exist_ok=True)
    BROWSER.mkdir(parents=True, exist_ok=True)
    big = draw(1024)
    small = draw(256, glyph=False)
    big.resize((512, 512), Image.Resampling.LANCZOS).save(ASSETS / "icon.png")
    frames = {n: (big if n >= 48 else small).resize((n, n), Image.Resampling.LANCZOS) for n in (16, 24, 32, 48, 64, 128, 256)}
    frames[256].save(ASSETS / "icon.ico", sizes=[(n, n) for n in frames], append_images=[frames[n] for n in frames if n != 256])
    for n in (16, 32, 48, 128):
        frames.get(n, big.resize((n, n), Image.Resampling.LANCZOS)).save(BROWSER / f"icon{n}.png")
    # a preview sheet for checking the small sizes
    sheet = Image.new("RGBA", (600, 280), (240, 240, 244, 255))
    x = 10
    for n in (256, 128, 64, 48, 32, 24, 16):
        sheet.alpha_composite(frames[n], (x, 10 + (256 - n) // 2))
        x += n + 12
    sheet.save(ROOT / "tools" / "icon_preview.png")
    print("icons written to", ASSETS, "and", BROWSER)


if __name__ == "__main__":
    main()
