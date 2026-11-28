
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app.config import Settings
from app.main import create_app


@pytest.fixture(scope="session")
def images_dir(tmp_path_factory):
    d = tmp_path_factory.mktemp("images")
    for i in range(3):
        Image.new("RGB", (64, 36), (i * 40, 80, 120)).save(d / f"img{i:03d}.jpg", "JPEG")
    return str(d)


@pytest.fixture(scope="session")
def settings(images_dir):
    return Settings(detector_backend="fake", camera_mode="local", images_dir=images_dir,
                    # 32 is the shipped value. It used to be 2 here, which passed only
                    # because admission control was broken: the slot was taken inside
                    # predict_batch, long after the check, so concurrent callers were never
                    # actually limited. With the fix a limit of 2 sheds the single-flight
                    # test's ten callers, so the shedding test now sets its own limit.
                    num_carparks=12, max_n=5, inference_queue_limit=32, log_level="WARNING",
                    user_cache_ttl_seconds=0.2, cache_ttl_seconds=0.2)


@pytest.fixture(scope="session")
def client(settings):
    with TestClient(create_app(settings)) as c:
        yield c
