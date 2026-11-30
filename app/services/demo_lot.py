"""The synthetic car park of demo mode: how it is drawn, and how the stand-in detector reads it.

Demo mode has no YOLO weights, so the pictures are drawn here and the stand-in detector counts what was
drawn. Drawing and reading live in one module so they cannot drift apart: a picture, its counts and the
boxes on the annotated frame always agree. Any other image, such as the tiny ones the tests use, is not
a demo lot and `read` returns None for it.
"""

import random

from PIL import Image, ImageDraw

W, H, COLS, ROWS = 640, 360, 10, 4
ASPHALT = (88, 92, 96)
BAY_W, BAY_H = W // COLS, H // ROWS
INSET = 8
# A car is drawn at least this far from the asphalt colour, and a bay counts as occupied beyond a smaller
# distance, so JPEG compression cannot flip a bay.
CAR_DISTANCE = 120
OCCUPIED_DISTANCE = 60

Box = tuple[int, int, int, int]


def _distance(a: tuple[int, int, int], b: tuple[int, int, int]) -> int:
    return sum(abs(x - y) for x, y in zip(a, b, strict=True))


def bay_boxes() -> list[Box]:
    """The car rectangle of every bay, left to right, top to bottom."""
    return [(c * BAY_W + INSET, r * BAY_H + INSET, (c + 1) * BAY_W - INSET, (r + 1) * BAY_H - INSET)
            for r in range(ROWS) for c in range(COLS)]


def render(seed: int) -> tuple[Image.Image, int]:
    """A top-down lot with some bays holding a coloured car. Returns the image and how many bays are taken."""
    rng = random.Random(seed)
    img = Image.new("RGB", (W, H), ASPHALT)
    d = ImageDraw.Draw(img)
    taken = 0
    for r in range(ROWS):
        for c in range(COLS):
            x0, y0 = c * BAY_W, r * BAY_H
            d.rectangle([x0 + 2, y0 + 2, x0 + BAY_W - 2, y0 + BAY_H - 2], outline=(220, 220, 210), width=1)
            if rng.random() < 0.55:
                colour = (rng.randint(40, 220), rng.randint(40, 220), rng.randint(40, 220))
                while _distance(colour, ASPHALT) < CAR_DISTANCE:
                    colour = (rng.randint(40, 220), rng.randint(40, 220), rng.randint(40, 220))
                d.rounded_rectangle([x0 + INSET, y0 + INSET, x0 + BAY_W - INSET, y0 + BAY_H - INSET],
                                    radius=6, fill=colour)
                taken += 1
    return img, taken


def read(img: Image.Image) -> list[tuple[Box, bool]] | None:
    """Each bay's box and whether it holds a car, or None if this is not a demo lot picture."""
    if img.size != (W, H):
        return None
    rgb = img.convert("RGB")
    out = []
    for box in bay_boxes():
        centre = ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
        out.append((box, _distance(rgb.getpixel(centre), ASPHALT) > OCCUPIED_DISTANCE))
    return out
