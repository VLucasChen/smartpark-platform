"""Demo mode: the stand-in detector counts what was drawn, so counts, picture and boxes agree."""

import asyncio
import base64
import io

import pytest
from PIL import Image

from app.services import demo_lot
from app.services.detector import FakeDetector

SEEDS = range(2 * len(demo_lot.LAYOUTS))        # every layout, twice


def _detect(img, annotate=False):
    return asyncio.run(FakeDetector(delay_seconds=0).predict_batch([img], annotate=annotate))[0]


@pytest.mark.parametrize("seed", SEEDS)
def test_the_count_equals_the_cars_that_were_drawn(seed):
    img, taken, total = demo_lot.render(seed)
    out = _detect(img)
    assert out.occupied_spaces == taken
    assert out.available_spaces == total - taken


@pytest.mark.parametrize("seed", SEEDS)
def test_the_count_survives_jpeg_compression(seed):
    # The service reads frames as JPEG, as a camera would send them.
    img, taken, total = demo_lot.render(seed)
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=85)
    out = _detect(Image.open(io.BytesIO(buf.getvalue())))
    assert (out.occupied_spaces, out.available_spaces) == (taken, total - taken)


def test_car_parks_differ_in_size():
    totals = {demo_lot.render(s)[2] for s in SEEDS}
    assert len(totals) == len(demo_lot.LAYOUTS) and len(totals) >= 5


def test_the_layout_is_read_back_from_the_picture():
    for layout in range(len(demo_lot.LAYOUTS)):
        img, _, total = demo_lot.render(layout)
        assert demo_lot.layout_of(img) == layout
        assert len(demo_lot.read(img)) == total == demo_lot.total_bays(layout)


def test_a_layout_is_never_mistaken_for_a_coarser_or_finer_one():
    # Layouts with the same number of columns share every vertical line, so this is the case that needs
    # the horizontal lines; and a finer layout contains the lines of a coarser one.
    import io
    for seed in range(4 * len(demo_lot.LAYOUTS)):
        img, _, _ = demo_lot.render(seed)
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality=60)
        assert demo_lot.layout_of(Image.open(io.BytesIO(buf.getvalue()))) == seed % len(demo_lot.LAYOUTS)


def test_a_blank_picture_of_the_right_size_is_not_a_demo_lot():
    assert demo_lot.layout_of(Image.new("RGB", (demo_lot.W, demo_lot.H), demo_lot.ASPHALT)) is None


def test_the_two_orderings_can_disagree():
    # 24 of 40 is more spaces than 18 of 24, but a smaller share. With one size the two sorts
    # would always agree and one of them would be pointless.
    a, b = (24, 40), (18, 24)
    assert a[0] > b[0] and a[0] / a[1] < b[0] / b[1]
    results = [(s, demo_lot.render(s)) for s in SEEDS]
    free = {s: total - taken for s, (_, taken, total) in results}
    share = {s: (total - taken) / total for s, (_, taken, total) in results}
    assert sorted(free, key=lambda s: -free[s]) != sorted(share, key=lambda s: -share[s])


@pytest.mark.parametrize("seed", range(len(demo_lot.LAYOUTS)))
def test_the_annotated_frame_boxes_every_bay_and_keeps_the_picture(seed):
    img, taken, total = demo_lot.render(seed)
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
    assert (cyan, blue) == (taken, total - taken)


def test_a_picture_that_is_not_a_demo_lot_keeps_the_made_up_counts():
    out = _detect(Image.new("RGB", (64, 36), (10, 80, 120)))
    assert 0 <= out.available_spaces <= 60 and 0 <= out.occupied_spaces <= 60
    assert demo_lot.read(Image.new("RGB", (64, 36))) is None
    assert demo_lot.read(Image.new("RGB", (demo_lot.W, demo_lot.H), (10, 80, 120))) is None


def test_the_same_frame_always_gives_the_same_result():
    img, _, _ = demo_lot.render(5)
    a, b = _detect(img), _detect(img)
    assert (a.available_spaces, a.confidence_score) == (b.available_spaces, b.confidence_score)
