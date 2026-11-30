"""Every error the API sends has the same fields, and the examples in the API reference are true.

The README and the reference both promise `status`, `msg` and `request_id` on every error. That used to be
false for most of them: only validation errors carried a request id in the body.
"""

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.services.parking import ServiceOverloaded

COMMON = {"status", "msg", "request_id"}


def _assert_shape(r, code, extra=()):
    body = r.json()
    assert r.status_code == code, (r.status_code, body)
    assert set(body) >= COMMON, f"{code}: missing {COMMON - set(body)} in {sorted(body)}"
    assert body["status"] == "error" and body["msg"]
    assert body["request_id"], "the body's request id must not be empty"
    assert body["request_id"] == r.headers["x-request-id"], "body and header must carry the same id"
    for key in extra:
        assert key in body, f"{code}: expected '{key}' in {sorted(body)}"


@pytest.fixture
def app_and_client(images_dir):
    s = Settings(detector_backend="fake", camera_mode="local", images_dir=images_dir, num_carparks=10,
                 request_timeout_seconds=1.0, log_level="ERROR", _env_file=None)
    app = create_app(s)
    with TestClient(app, raise_server_exceptions=False) as c:
        yield app, c


def test_not_found_on_each_endpoint(app_and_client):
    _, c = app_and_client
    _assert_shape(c.get("/api/annotate-carpark", params={"carpark_id": "NOPE"}), 404, ["carpark_id"])
    _assert_shape(c.get("/api/takephoto", params={"carpark_id": "NOPE"}), 404, ["carpark_id"])


def test_the_frameworks_own_errors_use_the_same_shape(app_and_client):
    _, c = app_and_client
    _assert_shape(c.get("/api/this-does-not-exist"), 404)
    _assert_shape(c.post("/api/find-carparks", params={"uuid": "x", "n": 1}), 405)
    assert "detail" not in c.get("/api/this-does-not-exist").json()


def test_validation_error_keeps_its_details(app_and_client):
    _, c = app_and_client
    r = c.get("/api/find-carparks", params={"uuid": "x", "n": 0})
    _assert_shape(r, 422, ["errors"])
    assert r.json()["errors"][0]["loc"] == ["query", "n"]


def test_overloaded_deadline_and_camera_failure_on_find(app_and_client):
    app, c = app_and_client
    svc = app.state.parking
    original = svc.find_carparks

    async def overloaded(uuid, n):
        raise ServiceOverloaded()

    svc.find_carparks = overloaded
    r = c.get("/api/find-carparks", params={"uuid": "u", "n": 2})
    _assert_shape(r, 503, ["uuid", "requested_n", "results"])
    assert r.headers["retry-after"] == "1"

    async def hang(uuid, n):
        await asyncio.sleep(30)

    svc.find_carparks = hang
    r = c.get("/api/find-carparks", params={"uuid": "u", "n": 2})
    _assert_shape(r, 504, ["uuid", "requested_n", "results"])
    assert r.headers["retry-after"] == "5"

    class NoResults:
        results, queried, failed, inference_ms, cached = [], 0, 0, 0.0, False

    async def none(uuid, n):
        return NoResults()

    svc.find_carparks = none
    _assert_shape(c.get("/api/find-carparks", params={"uuid": "u", "n": 2}), 502, ["uuid", "requested_n", "results"])
    svc.find_carparks = original


def test_overloaded_deadline_and_camera_failure_on_annotate(app_and_client):
    app, c = app_and_client
    svc = app.state.parking
    from app.services.camera import CameraError

    async def overloaded(cid):
        raise ServiceOverloaded()

    async def hang(cid):
        await asyncio.sleep(30)

    async def camera(cid):
        raise CameraError("camera CBD_001 returned nothing")

    for fn, code in ((overloaded, 503), (hang, 504), (camera, 502)):
        svc.annotate = fn
        _assert_shape(c.get("/api/annotate-carpark", params={"carpark_id": "CBD_001"}), code, ["carpark_id"])


def test_an_unhandled_exception_is_the_same_shape_and_hides_the_cause(app_and_client):
    app, c = app_and_client

    async def boom(uuid, n):
        raise RuntimeError("secret internal detail")

    app.state.parking.find_carparks = boom
    r = c.get("/api/find-carparks", params={"uuid": "u", "n": 1})
    _assert_shape(r, 500)
    assert "secret" not in r.text


def test_the_examples_in_the_api_reference_have_the_fields_the_api_returns(app_and_client):
    """The reference shows an example body for each error; each must include the common fields."""
    _, c = app_and_client
    spec = c.get("/openapi.json").json()
    seen = 0
    for path, item in spec["paths"].items():
        if path in ("/healthz", "/readyz"):
            continue                    # probes answer Kubernetes with a small status body of their own
        for op in item.values():
            for code, resp in op["responses"].items():
                if code == "200" or code.startswith("2"):
                    continue
                example = resp.get("content", {}).get("application/json", {}).get("example")
                if example is None:
                    continue
                seen += 1
                assert set(example) >= COMMON, f"{path} {code}: the documented example lacks {COMMON - set(example)}"
    assert seen >= 8, "expected the reference to document the error bodies"
