"""Demo mode: the stand-in detector counts what was drawn, so counts, picture and boxes agree."""

import asyncio
import base64
import io

import pytest
from PIL import Image

from app.services import demo_lot
from app.services.detector import FakeDetector


def _detect(img, annotate=False):
    return asyncio.run(FakeDetector(delay_seconds=0).predict_batch([img], annotate=annotate))[0]


@pytest.mark.parametrize("seed", range(12))
def test_the_count_equals_the_cars_that_were_drawn(seed):
    img, taken = demo_lot.render(seed)
    out = _detect(img)
    assert out.occupied_spaces == taken
    assert out.available_spaces == demo_lot.COLS * demo_lot.ROWS - taken


@pytest.mark.parametrize("seed", range(12))
def test_the_count_survives_jpeg_compression(seed):
    # The service reads frames as JPEG, as a camera would send them.
    img, taken = demo_lot.render(seed)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    assert _detect(Image.open(io.BytesIO(buf.getvalue()))).occupied_spaces == taken


def test_the_annotated_frame_boxes_every_bay_and_keeps_the_picture():
    img, taken = demo_lot.render(3)
    out = _detect(img, annotate=True)
    frame = Image.open(io.BytesIO(base64.b64decode(out.annotated_jpeg_b64))).convert("RGB")
    assert frame.size == img.size and frame.tobytes() != img.convert("RGB").tobytes()
    blue = cyan = 0
    for (x0, y0, _x1, y1), occupied in demo_lot.read(img):
        # The box outline sits 4 px outside the car; sample a point on its left edge.
        px = frame.getpixel((x0 - 4, (y0 + y1) // 2))
        if occupied:
            cyan += px[2] > 150 and px[1] > 150 and px[0] < 90
        else:
            blue += px[2] > 200 and px[0] < 90 and px[1] < 120
    assert (cyan, blue) == (taken, demo_lot.COLS * demo_lot.ROWS - taken)


def test_a_picture_that_is_not_a_demo_lot_keeps_the_made_up_counts():
    out = _detect(Image.new("RGB", (64, 36), (10, 80, 120)))
    assert 0 <= out.available_spaces <= 60 and 0 <= out.occupied_spaces <= 60
    assert demo_lot.read(Image.new("RGB", (64, 36))) is None


def test_the_same_frame_always_gives_the_same_result():
    img, _ = demo_lot.render(5)
    a, b = _detect(img), _detect(img)
    assert (a.available_spaces, a.confidence_score) == (b.available_spaces, b.confidence_score)
