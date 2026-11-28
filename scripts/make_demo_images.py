#!/usr/bin/env python3
"""Generate a few synthetic car-park images so the service can run without the real dataset.

The fake detector ignores pixel content, so these only need to be valid JPEGs; they are drawn as
a top-down lot (grey asphalt, painted bays, some coloured "cars") so the annotated output and the
photo endpoint look sensible in a demo.
"""

import random
import sys
from pathlib import Path

from PIL import Image, ImageDraw

W, H, COLS, ROWS = 640, 360, 10, 4


def lot(seed: int) -> Image.Image:
    rng = random.Random(seed)
    img = Image.new("RGB", (W, H), (88, 92, 96))
    d = ImageDraw.Draw(img)
    bw, bh = W // COLS, H // ROWS
    for r in range(ROWS):
        for c in range(COLS):
            x0, y0 = c * bw, r * bh
            d.rectangle([x0 + 2, y0 + 2, x0 + bw - 2, y0 + bh - 2], outline=(220, 220, 210), width=1)
            if rng.random() < 0.55:
                colour = tuple(rng.randint(40, 220) for _ in range(3))
                d.rounded_rectangle([x0 + 8, y0 + 8, x0 + bw - 8, y0 + bh - 8], radius=6, fill=colour)
    return img


def main(out: str, count: int = 12) -> None:
    path = Path(out)
    path.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        lot(i).save(path / f"demo_{i:03d}.jpg", "JPEG", quality=85)
    print(f"wrote {count} images to {path}")


if __name__ == "__main__":
    main(*(sys.argv[1:2] or ["demo_data/images"]))
