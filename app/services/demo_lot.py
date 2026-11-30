"""The synthetic car parks of demo mode: how they are drawn, and how the stand-in detector reads them.

Demo mode has no YOLO weights, so the pictures are drawn here and the stand-in detector counts what was
drawn. Drawing and reading live in one module so they cannot drift apart: a picture, its counts and the
boxes on the annotated frame always agree. Any other image, such as the tiny ones the tests use, is not a
demo lot and `read` returns None for it.

Car parks differ in size, as real ones do, which is what makes "most free spaces" and "highest share free"
rank differently. A real system defines each camera's bays once, by calibration. Here `read` works the layout
out from the picture: each layout paints the painted outline of its bays in different places, and the layout
whose outlines are all found in the picture is the one drawn. The test is on the lines' positions, which JPEG
compression does not move.
"""

import random

from PIL import Image, ImageDraw

W, H = 640, 360
# (columns, rows). The totals differ on purpose: 40, 24, 18, 10, 60 and 30 bays.
LAYOUTS = [(10, 4), (8, 3), (6, 3), (5, 2), (10, 6), (6, 5)]
ASPHALT = (88, 92, 96)
OUTLINE = (220, 220, 210)
INSET = 8
# A car is drawn at least this far from the asphalt colour, and a bay counts as occupied beyond a smaller
# distance, so JPEG compression cannot flip a bay.
CAR_DISTANCE = 120
OCCUPIED_DISTANCE = 60

Box = tuple[int, int, int, int]


def _distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True))


def total_bays(layout: int) -> int:
    cols, rows = LAYOUTS[layout]
    return cols * rows


def bay_boxes(layout: int) -> list[Box]:
    """The car rectangle of every bay in a layout, left to right, top to bottom."""
    cols, rows = LAYOUTS[layout]
    bw, bh = W // cols, H // rows
    return [(c * bw + INSET, r * bh + INSET, (c + 1) * bw - INSET, (r + 1) * bh - INSET)
            for r in range(rows) for c in range(cols)]


def render(seed: int) -> tuple[Image.Image, int, int]:
    """A top-down lot with some bays holding a coloured car.

    Returns the image, how many bays are taken, and how many bays there are. The layout cycles with the
    seed, so a set of pictures covers every size."""
    layout = seed % len(LAYOUTS)
    cols, rows = LAYOUTS[layout]
    rng = random.Random(seed)
    img = Image.new("RGB", (W, H), ASPHALT)
    d = ImageDraw.Draw(img)
    bw, bh = W // cols, H // rows
    taken = 0
    for r in range(rows):
        for c in range(cols):
            x0, y0 = c * bw, r * bh
            d.rectangle([x0 + 2, y0 + 2, x0 + bw - 2, y0 + bh - 2], outline=OUTLINE, width=1)
            if rng.random() < 0.55:
                colour = (rng.randint(40, 220), rng.randint(40, 220), rng.randint(40, 220))
                while _distance(colour, ASPHALT) < CAR_DISTANCE:
                    colour = (rng.randint(40, 220), rng.randint(40, 220), rng.randint(40, 220))
                d.rounded_rectangle([x0 + INSET, y0 + INSET, x0 + bw - INSET, y0 + bh - INSET],
                                    radius=6, fill=colour)
                taken += 1
    return img, taken, cols * rows


def _outline_points(layout: int) -> list[tuple[int, int]]:
    """A point on the top edge and one on the left edge of every bay's outline.

    Both directions are needed: two layouts with the same number of columns share every vertical line and
    differ only in their horizontal ones."""
    cols, rows = LAYOUTS[layout]
    bw, bh = W // cols, H // rows
    pts = []
    for r in range(rows):
        for c in range(cols):
            pts.append((c * bw + bw // 2, r * bh + 2))          # top edge
            pts.append((c * bw + 2, r * bh + bh // 2))          # left edge
    return pts


def _painted(rgb: Image.Image, x: int, y: int) -> bool:
    """Is there outline paint within one pixel of (x, y)? Compression can shift a one-pixel line a little."""
    lightest = max(sum(rgb.getpixel((min(W - 1, max(0, x + dx)), min(H - 1, max(0, y + dy)))))
                   for dx in (-1, 0, 1) for dy in (-1, 0, 1))
    return lightest > (sum(OUTLINE) + sum(ASPHALT)) / 2


def layout_of(img: Image.Image) -> int | None:
    """Which layout a picture uses, or None if it is not a demo lot.

    A layout matches when its outlines are found in the picture. A finer layout's outlines include those of
    a coarser one, so a picture also matches every coarser layout; the finest match is the one that was
    drawn. A picture that matches none is not a demo lot."""
    if img.size != (W, H):
        return None
    rgb = img.convert("RGB")
    best = None
    for layout in range(len(LAYOUTS)):
        pts = _outline_points(layout)
        if sum(_painted(rgb, x, y) for x, y in pts) / len(pts) >= 0.97 and (
                best is None or total_bays(layout) > total_bays(best)):
            best = layout
    return best


def read(img: Image.Image) -> list[tuple[Box, bool]] | None:
    """Each bay's box and whether it holds a car, or None if this is not a demo lot picture."""
    layout = layout_of(img)
    if layout is None:
        return None
    rgb = img.convert("RGB")
    out = []
    for box in bay_boxes(layout):
        centre = ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
        out.append((box, _distance(rgb.getpixel(centre), ASPHALT) > OCCUPIED_DISTANCE))
    return out
