#!/usr/bin/env python3
"""Generate synthetic car-park images so the service can run without the real dataset.

They are drawn by app/services/demo_lot.py, the same module the stand-in detector reads them with, so
the counts and the boxes it reports always match what was drawn.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.demo_lot import render  # noqa: E402


def main(out: str, count: int = 36) -> None:
    path = Path(out)
    path.mkdir(parents=True, exist_ok=True)
    for i in range(count):
        img, taken, total = render(i)
        img.save(path / f"demo_{i:03d}.jpg", "JPEG", quality=85)
    print(f"wrote {count} images to {path}")


if __name__ == "__main__":
    main(*(sys.argv[1:2] or ["demo_data/images"]))
