"""Draw the app icon (the same picture as static/icon.svg) as a Windows .ico.

Run: python tools/make_icon.py   (needs Pillow; the .ico is committed)
"""

from pathlib import Path

from PIL import Image, ImageDraw

OUT = Path(__file__).resolve().parent.parent / "src" / "py2rs" / "app" / "static" / "icon.ico"
S = 1024  # draw big, then let Pillow scale down to each icon size


def main() -> None:
    k = S / 64
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([4 * k, 4 * k, 60 * k, 60 * k], radius=12 * k, fill=255)
    art = Image.new("RGBA", (S, S), "#2B3A47")
    d = ImageDraw.Draw(art)
    d.polygon([(0, 0), (S, 0), (0, S)], fill="#8FA3B1")
    d.polygon([(S, 8 * k), (S, S), (8 * k, S)], fill="#B4471F")
    d.line([(10 * k, 54 * k), (54 * k, 10 * k)], fill="#F3F5F5", width=round(3 * k))
    for x, y in [(10, 54), (54, 10)]:
        r = 1.5 * k
        d.ellipse([x * k - r, y * k - r, x * k + r, y * k + r], fill="#F3F5F5")
    img.paste(art, (0, 0), mask)
    img.save(OUT, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"wrote {OUT}")


if __name__ == "__main__":
    main()
