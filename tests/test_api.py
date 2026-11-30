import base64
import io
import time
import types

from PIL import Image


def test_health_and_ready(client):
    assert client.get("/healthz").json() == {"status": "ok"}
    assert client.get("/readyz").json()["status"] == "ready"


def test_find_carparks_shape(client):
    r = client.get("/api/find-carparks", params={"uuid": "u1", "n": 3})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["uuid"] == "u1" and body["status"] == "success" and body["requested_n"] == 3
    assert body["queried_carparks"] == 6                      # >= 2n car parks scanned
    assert len(body["results"]) == 3
    avail = [x["available_spaces"] for x in body["results"]]
    assert avail == sorted(avail, reverse=True)               # best first
    assert set(body["results"][0]) >= {"carpark_id", "name", "available_spaces", "confidence_score"}
    assert body["speed_inference"].endswith(" ms")
    assert "x-request-id" in r.headers


def test_find_carparks_user_cache(client):
    a = client.get("/api/find-carparks", params={"uuid": "cache-user", "n": 2}).json()
    b = client.get("/api/find-carparks", params={"uuid": "cache-user", "n": 2}).json()
    assert a["cached"] is False and b["cached"] is True
    assert a["results"] == b["results"]


def test_find_carparks_clamps_large_n(client):
    """A clamp must not erase what the caller asked for.

    `requested_n` previously reported the clamped value, so a request for 1000 came back
    saying 5 was requested and the original was recoverable only by parsing `msg`.
    """
    body = client.get("/api/find-carparks", params={"uuid": "u2", "n": 1000}).json()
    assert body["requested_n"] == 1000, "requested_n echoes the caller's n"
    assert body["returned_n"] == 5, "returned_n is what the clamp allowed"
    assert "clamped" in body["msg"]
    assert body["queried_carparks"] == 10


def test_find_carparks_validation(client):
    assert client.get("/api/find-carparks", params={"n": 3}).status_code == 422       # uuid missing
    assert client.get("/api/find-carparks", params={"uuid": "x", "n": 0}).status_code == 422
    assert client.get("/api/find-carparks", params={"uuid": "x", "n": "abc"}).status_code == 422


def test_takephoto(client):
    r = client.get("/api/takephoto", params={"carpark_id": "CBD_001"})
    assert r.status_code == 200
    body = r.json()
    img = Image.open(io.BytesIO(base64.b64decode(body["image_base64"])))
    assert img.size == (64, 36) and body["image_filename"].startswith("img")
    assert client.get("/api/takephoto", params={"carpark_id": "NOPE"}).status_code == 404


def test_annotate(client):
    r = client.get("/api/annotate-carpark", params={"carpark_id": "CBD_002"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "success" and body["carpark_id"] == "CBD_002"
    Image.open(io.BytesIO(base64.b64decode(body["image_base64"])))     # valid image
    assert client.get("/api/annotate-carpark", params={"carpark_id": "CBD_002"}).json()["cached"] is True
    r = client.get("/api/annotate-carpark", params={"carpark_id": "CBD_999"})
    assert r.status_code == 404 and r.json()["status"] == "error"


def test_ops_endpoints(client):
    time.sleep(0.25)                                       # let caches expire so a fresh scan happens
    client.get("/api/find-carparks", params={"uuid": "ops-a", "n": 1})
    client.get("/api/find-carparks", params={"uuid": "ops-b", "n": 1})
    cps = client.get("/api/ops/carparks").json()
    assert cps["count"] == 12 and cps["scanned"] >= 2
    au = client.get("/api/ops/active-users").json()
    assert au["window_seconds"] == 30 and au["active_users"] >= 2
    body = client.get("/api/ops/requests", params={"limit": 5}).json()
    reqs = body["requests"]
    assert reqs and {"path", "uuid", "status", "latency_ms", "time"} <= set(reqs[0])
    # `count` must describe what came back. It used to echo the limit, so an empty log
    # reported 100 requests - an operator endpoint that misreports is worse than none.
    assert body["count"] == len(reqs), "count is the number of records returned"
    assert body["limit"] == 5
    big = client.get("/api/ops/requests", params={"limit": 2000}).json()
    assert big["count"] == len(big["requests"]) < 2000, "count must not echo an unmet limit"
    assert client.get("/api/ops/stats").json()["detector"]["backend"] == "fake"
    dash = client.get("/api/ops/dashboard")
    # A 200 alone would pass on a blank page; check the page actually carries the numbers.
    assert dash.status_code == 200
    assert "detection_cache" in dash.text and "smartpark" in dash.text.lower()
    png = client.get("/api/ops/dashboard.png")
    assert png.status_code == 200 and png.content[:8] == b"\x89PNG\r\n\x1a\n"


def test_structured_log_contract(client, caplog, capsys):
    """Spec 4.3 'Application Logging': every line must carry a timestamp, a severity
    level, the service name and the request/user UUID, at DEBUG/INFO/ERROR severities."""
    import json
    import logging

    from app.logging_config import JsonFormatter, request_id_var, user_uuid_var

    fmt = JsonFormatter("smartpark-api")
    rid = request_id_var.set("req-abc123")
    uid = user_uuid_var.set("user-xyz")
    try:
        for level in (logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR):
            rec = logging.LogRecord("smartpark.test", level, __file__, 1, "probe", None, None)
            rec.data = {"carpark_id": "CBD_001"}
            line = json.loads(fmt.format(rec))
            assert line["level"] == logging.getLevelName(level)
            assert line["service"] == "smartpark-api"
            assert line["request_id"] == "req-abc123"
            assert line["uuid"] == "user-xyz"
            assert line["carpark_id"] == "CBD_001"       # structured extras survive
            assert line["ts"].startswith("20") and line["ts"].endswith("+00:00")
    finally:
        request_id_var.reset(rid)
        user_uuid_var.reset(uid)


def test_exception_is_logged_with_traceback():
    """An unhandled error must be logged at ERROR with the traceback attached."""
    import json
    import logging
    import sys

    from app.logging_config import JsonFormatter

    fmt = JsonFormatter("smartpark-api")
    try:
        raise ValueError("camera exploded")
    except ValueError:
        rec = logging.LogRecord("smartpark.test", logging.ERROR, __file__, 1,
                                "unhandled error", None, sys.exc_info())
    line = json.loads(fmt.format(rec))
    assert line["level"] == "ERROR"
    assert "camera exploded" in line["exc"]


def test_connection_recycling_closes_periodically(images_dir):
    """Every Nth response must carry `Connection: close` so L4-pinned clients rebalance."""
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    s = Settings(detector_backend="fake", camera_mode="local", images_dir=images_dir,
                 num_carparks=10, max_requests_per_connection=3, log_level="WARNING", _env_file=None)
    with TestClient(create_app(s)) as c:
        closes = [c.get("/healthz").headers.get("connection", "").lower() == "close" for _ in range(9)]
    assert closes.count(True) == 3                      # every 3rd response
    assert closes == [False, False, True] * 3


def test_connection_recycling_disabled_by_default(client):
    """With the L7 Ingress in front the feature is off, so no response forces a close."""
    assert client.get("/healthz").headers.get("connection", "").lower() != "close"


def test_readyz_is_deep_and_catches_a_broken_model(images_dir):
    """/readyz must prove the model can infer, not just that a flag is set.

    A pod whose model has failed but whose `ready` flag is True would keep receiving
    load-balancer traffic while returning 500s. The probe therefore runs a real (tiny)
    forward pass, cached so it does not cost an inference every 5 seconds.
    """
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app
    from app.routers import health

    s = Settings(detector_backend="fake", camera_mode="local", images_dir=images_dir,
                 num_carparks=10, log_level="WARNING", _env_file=None)
    app = create_app(s)
    with TestClient(app) as c:
        health._last_probe = (0.0, False)          # bypass the probe cache
        assert c.get("/readyz").status_code == 200

        # Break the model the way a real failure would: inference raises.
        async def broken(images, annotate=False):
            raise RuntimeError("CUDA error / corrupt weights / OOM")

        app.state.parking.detector.predict_batch = broken
        health._last_probe = (0.0, False)
        r = c.get("/readyz")
        assert r.status_code == 503, "a pod that cannot infer must not be Ready"
        assert r.json()["status"] == "degraded"

        # Liveness stays shallow on purpose: a slow or degraded model must not trigger
        # a restart loop, only removal from the load balancer.
        assert c.get("/healthz").status_code == 200


def test_core_api_enforces_a_server_side_deadline(images_dir):
    """A stuck request must not hold a worker forever; it must return 504."""
    import asyncio

    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    # 1 s is the configured lower bound: a production deadline below that would reject
    # legitimate inference, so the test uses the smallest legal value rather than
    # weakening the constraint.
    s = Settings(detector_backend="fake", camera_mode="local", images_dir=images_dir,
                 num_carparks=10, request_timeout_seconds=1.0, log_level="WARNING", _env_file=None)
    app = create_app(s)
    with TestClient(app) as c:
        async def hang(images, annotate=False, hold=None):
            await asyncio.sleep(30)                # far longer than the deadline

        app.state.parking.detector.predict_batch = hang
        r = c.get("/api/find-carparks", params={"uuid": "slow", "n": 1})
        assert r.status_code == 504, f"expected 504 gateway timeout, got {r.status_code}"
        assert "deadline" in r.json()["msg"]
        assert r.headers.get("retry-after") == "5"


def test_readyz_never_blocks_on_inference_when_a_verdict_exists(images_dir):
    """A busy pod must not be evicted from the Service for being busy.

    Measured under overload (99 car parks, 30 users, one pod): a /readyz that awaited the
    forward pass exceeded the kubelet's 3 s probe timeout 16 times in 99 s and the pod went
    NotReady while it was healthy, only saturated. With one replica that empties the
    Service's endpoints entirely, so congestion becomes an outage. The probe therefore
    answers from the last verdict and refreshes in the background.
    """
    import asyncio
    import time as _time

    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app
    from app.routers import health

    s = Settings(detector_backend="fake", camera_mode="local", images_dir=images_dir,
                 num_carparks=10, readiness_probe_cache_seconds=0.01,
                 log_level="WARNING", _env_file=None)
    app = create_app(s)
    with TestClient(app) as c:
        health._last_probe = (0.0, False)                 # module state is global; start clean
        health._refresh = None
        assert c.get("/readyz").status_code == 200        # first call establishes a verdict

        async def slow(images, annotate=False):
            await asyncio.sleep(5)                        # far longer than the 3 s probe timeout
            return []

        app.state.parking.detector.predict_batch = slow
        health._last_probe = (_time.monotonic() - 10, True)   # stale, but a verdict exists

        start = _time.perf_counter()
        r = c.get("/readyz")
        elapsed = _time.perf_counter() - start

        assert r.status_code == 200, "a stale verdict must still answer, not hang"
        assert elapsed < 1.0, (
            f"/readyz blocked for {elapsed:.1f}s on inference — the kubelet times out at 3 s "
            "and would mark a merely-busy pod NotReady"
        )


def test_the_first_readyz_probe_does_not_depend_on_the_host_uptime(images_dir, monkeypatch):
    """/readyz answered 500 on a freshly booted host.

    "Never probed" was inferred from `time.monotonic() - 0.0 >= cache window`, but monotonic
    time counts from the host's boot. Cloud Run's sandboxes had been up for seconds, so the
    first probe was judged fresh, no refresh started, and the handler awaited None. GKE nodes
    had been up for days, so it never showed there.
    """
    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app
    from app.routers import health

    s = Settings(detector_backend="fake", camera_mode="local", images_dir=images_dir,
                 num_carparks=10, readiness_probe_cache_seconds=30, log_level="WARNING",
                 _env_file=None)
    with TestClient(create_app(s)) as c:
        health._last_probe = (0.0, False)
        health._refresh = None
        # A host up for 5 seconds. Only this module's clock is replaced: patching
        # time.monotonic itself would freeze the event loop's clock and hang the test.
        monkeypatch.setattr(health, "time", types.SimpleNamespace(monotonic=lambda: 5.0))
        r = c.get("/readyz")
        assert r.status_code == 200 and r.json()["status"] == "ready"


def test_a_corrupt_frame_is_a_camera_fault_not_a_server_fault(images_dir):
    """One unreadable image must not become HTTP 500, nor lose the rest of the batch."""
    import dataclasses

    from fastapi.testclient import TestClient

    from app.config import Settings
    from app.main import create_app

    s = Settings(detector_backend="fake", camera_mode="local", images_dir=str(images_dir),
                 num_carparks=10, log_level="WARNING", _env_file=None)
    app = create_app(s)
    with TestClient(app) as c:
        real = app.state.camera.take_photo
        calls = {"n": 0}

        async def one_bad_frame(carpark):
            calls["n"] += 1
            photo = await real(carpark)
            if calls["n"] == 1:
                return dataclasses.replace(photo, data=b"not an image")
            return photo

        app.state.camera.take_photo = one_bad_frame
        app.state.parking.camera.take_photo = one_bad_frame

        r = c.get("/api/annotate-carpark", params={"carpark_id": "CBD_001"})
        assert r.status_code == 502, r.text          # a bad frame is the camera's fault
        assert "undecodable" in r.json()["msg"]

        r = c.get("/api/find-carparks", params={"uuid": "u1", "n": 3})
        assert r.status_code == 200, r.text          # the other car parks still answer
        assert r.json()["returned_n"] == 3


def test_ops_api_2_merges_the_request_logs_of_every_replica(images_dir, monkeypatch):
    """The active-users count is for the platform, not for whichever pod answered.

    Alice reaches both instances and bob only the second, so the platform has two users. Counted
    locally the instances answer 1 and 2; adding those gives 3. The sets have to be merged, not
    the counts added, or a user who reached both is double counted. This drives two real apps over
    ASGI, with discovery pointed at them.
    """
    from fastapi.testclient import TestClient
    from httpx import ASGITransport, AsyncClient

    from app.config import Settings
    from app.main import create_app
    from app.routers import ops

    def build():
        s = Settings(detector_backend="fake", camera_mode="local", images_dir=str(images_dir),
                     num_carparks=10, peer_service="peers.test", log_level="WARNING", _env_file=None)
        return create_app(s)

    app_a, app_b = build(), build()
    with TestClient(app_a) as a, TestClient(app_b) as b:
        a.get("/api/find-carparks", params={"uuid": "alice", "n": 1})
        b.get("/api/find-carparks", params={"uuid": "bob", "n": 1})
        b.get("/api/find-carparks", params={"uuid": "alice", "n": 1})    # same user, other pod

        assert a.get("/api/ops/active-users", params={"scope": "local"}).json()["active_users"] == 1
        assert b.get("/api/ops/active-users", params={"scope": "local"}).json()["active_users"] == 2

        async def fake_peers(settings):
            return ["peer-b"]

        async def fake_peer_uuids(client, addr, port, window):
            async with AsyncClient(transport=ASGITransport(app=app_b), base_url="http://peer") as c:
                r = await c.get("/api/ops/active-users", params={"window": window, "scope": "local"})
                return set(r.json()["uuids"])

        # monkeypatch, not assignment: restoring by hand put the *fake* back and leaked it into
        # every later test, which made the suite fail depending on the order it ran in.
        monkeypatch.setattr(ops, "_peer_addresses", fake_peers)
        monkeypatch.setattr(ops, "_peer_uuids", fake_peer_uuids)
        out = a.get("/api/ops/active-users").json()
        assert out["active_users"] == 2, out       # alice + bob, alice counted once
        assert out["pods_counted"] == 2
        assert out["pods_unreachable"] == 0
