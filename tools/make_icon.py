"""Draws the Isomill icon: a green board, copper traces with the milled
isolation groove around them, and a V-bit above. Writes isomill/www/icon.ico
(16-256 px) and icon.png. Needs Pillow: pip install pillow."""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
OUT = Path(__file__).resolve().parent.parent / "isomill" / "www"

BOARD_TOP, BOARD_BOT = (24, 120, 76), (10, 72, 44)
GROOVE = (5, 38, 22)
COPPER, COPPER_HI = (224, 146, 66), (246, 190, 120)
STEEL, STEEL_DARK, STEEL_HI = (196, 204, 212), (122, 132, 144), (236, 240, 244)


def draw() -> Image.Image:
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # board with a vertical gradient
    board = Image.new("RGBA", (S, S))
    bd = ImageDraw.Draw(board)
    for y in range(S):
        t = y / (S - 1)
        bd.line([(0, y), (S, y)], fill=tuple(round(a + (b - a) * t) for a, b in zip(BOARD_TOP, BOARD_BOT)) + (255,))
    d = ImageDraw.Draw(board)

    traces = [[(100, 770), (400, 770), (560, 610), (930, 610)],
              [(100, 905), (930, 905)]]
    pad = (770, 610)
    # isolation groove: the copper path widened, in dark
    for t in traces:
        d.line(t, fill=GROOVE, width=160, joint="curve")
        for p in t:
            d.ellipse([p[0] - 80, p[1] - 80, p[0] + 80, p[1] + 80], fill=GROOVE)
    d.ellipse([pad[0] - 120, pad[1] - 120, pad[0] + 120, pad[1] + 120], fill=GROOVE)
    # copper
    for t in traces:
        d.line(t, fill=COPPER, width=92, joint="curve")
        for p in t:
            d.ellipse([p[0] - 46, p[1] - 46, p[0] + 46, p[1] + 46], fill=COPPER)
    d.ellipse([pad[0] - 88, pad[1] - 88, pad[0] + 88, pad[1] + 88], fill=COPPER)
    d.ellipse([pad[0] - 30, pad[1] - 30, pad[0] + 30, pad[1] + 30], fill=GROOVE)
    # a thin highlight along the top edge of the copper
    d.line([(100, 742), (388, 742)], fill=COPPER_HI, width=12)
    d.line([(100, 877), (930, 877)], fill=COPPER_HI, width=12)

    # V-bit: shank with flutes, then the cone down to the tip
    x0, x1, tip = 400, 600, (500, 625)
    d.rectangle([x0, -10, x1, 300], fill=STEEL)
    d.rectangle([x1 - 50, -10, x1, 300], fill=STEEL_DARK)
    d.rectangle([x0 + 22, -10, x0 + 52, 300], fill=STEEL_HI)
    for k in range(-1, 3):
        y = 40 + k * 90
        d.polygon([(x0, y + 60), (x1, y), (x1, y + 26), (x0, y + 86)], fill=STEEL_DARK)
    d.polygon([(x0, 300), (x1, 300), tip], fill=STEEL)
    d.polygon([((x0 + x1) / 2, 300), (x1, 300), tip], fill=STEEL_DARK)
    d.line([(x0 + 37, 300), tip], fill=STEEL_HI, width=14)

    # rounded square mask
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, S - 1, S - 1], radius=190, fill=255)
    img.paste(board, (0, 0), mask)
    return img


if __name__ == "__main__":
    big = draw()
    sizes = [16, 24, 32, 48, 64, 128, 256]
    big.resize((256, 256), Image.LANCZOS).save(OUT / "icon.png")
    big.resize((256, 256), Image.LANCZOS).save(OUT / "icon.ico", sizes=[(s, s) for s in sizes])
    big.resize((512, 512), Image.LANCZOS).save(Path(__file__).resolve().parent.parent / "docs" / "images" / "icon-512.png")
    print("written", OUT / "icon.ico")
