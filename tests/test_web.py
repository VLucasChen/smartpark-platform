"""The web client: served by the API, and only talking to endpoints and fields that exist."""

import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "app" / "static"
APP_JS = (STATIC / "app.js").read_text()


def test_index_serves_the_web_client(client):
    r = client.get("/")
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
    assert "<title>SmartPark</title>" in r.text
    for asset in re.findall(r'(?:src|href)="(/static/[^"]+)"', r.text):
        a = client.get(asset)
        assert a.status_code == 200, asset
    assert client.get("/static/app.js").headers["content-type"].startswith(
        ("text/javascript", "application/javascript"))
    assert client.get("/static/style.css").headers["content-type"].startswith("text/css")


def test_the_client_only_calls_routes_the_api_has(client):
    # A renamed endpoint should fail here, not silently in a browser.
    routes = set(client.app.openapi()["paths"])
    called = set(re.findall(r'["`](/api/[a-z0-9/._-]+)', APP_JS))
    assert called, "expected the client to call the API"
    missing = sorted(p for p in called if p not in routes)
    assert not missing, f"client calls routes that do not exist: {missing}"


def test_the_fields_the_client_reads_are_in_the_responses(client):
    client.get("/api/find-carparks", params={"uuid": "web-contract", "n": 2})
    found = client.get("/api/find-carparks", params={"uuid": "web-contract", "n": 2}).json()
    assert {"returned_n", "requested_n", "queried_carparks", "cached", "speed_inference", "msg",
            "results"} <= set(found)
    assert {"carpark_id", "name", "available_spaces", "occupied_spaces",
            "confidence_score"} <= set(found["results"][0])

    parks = client.get("/api/ops/carparks").json()
    assert {"count", "scanned", "total_available_spaces", "carparks"} <= set(parks)
    assert {"carpark_id", "name", "available_spaces", "occupied_spaces",
            "last_updated"} <= set(parks["carparks"][0])

    users = client.get("/api/ops/active-users").json()
    assert {"window_seconds", "active_users", "pods_counted", "pods_unreachable"} <= set(users)

    stats = client.get("/api/ops/stats").json()
    assert {"pod", "uptime_seconds", "requests_shed"} <= set(stats)
    assert {"backend", "in_flight", "total_images"} <= set(stats["detector"])
    for cache in ("detection_cache", "user_cache"):
        assert {"hit_rate", "ttl_seconds", "entries"} <= set(stats[cache])

    cp = parks["carparks"][0]["carpark_id"]
    ann = client.get("/api/annotate-carpark", params={"carpark_id": cp}).json()
    assert {"name", "carpark_id", "available_spaces", "occupied_spaces", "cached", "speed_inference",
            "image_base64"} <= set(ann)


def test_errors_carry_what_the_client_shows(client):
    r = client.get("/api/annotate-carpark", params={"carpark_id": "NOPE_999"})
    assert r.status_code == 404 and r.json()["msg"]
    r = client.get("/api/find-carparks", params={"uuid": "x", "n": 0})
    assert r.status_code == 422 and r.json()["request_id"] and r.headers["x-request-id"]


def test_the_client_never_injects_html():
    # Car-park names and error messages are rendered as text nodes, never parsed as markup.
    assert "innerHTML" not in APP_JS and "insertAdjacentHTML" not in APP_JS


def test_every_element_the_script_looks_up_exists_in_the_page(client):
    # A renamed or removed id would throw in the browser and leave a blank section.
    html = client.get("/").text
    ids = set(re.findall(r'\$\("([\w-]+)"\)', APP_JS))
    assert ids, "expected the client to look elements up by id"
    missing = sorted(i for i in ids if f'id="{i}"' not in html)
    assert not missing, f"app.js looks up ids that index.html does not have: {missing}"


def test_every_link_in_the_page_opens(client):
    html = client.get("/").text
    links = {h for h in re.findall(r'href="(/[^"#]*)"', html) if not h.startswith("/static/")}
    assert {"/reference", "/docs", "/api/ops/dashboard"} <= links
    for link in sorted(links - {"/"}):
        assert client.get(link).status_code == 200, f"{link} does not open"


def test_the_filter_and_sort_controls_match_what_the_script_reads(client):
    html = client.get("/").text
    for sort in re.findall(r'data-sort="(\w+)"', html):
        assert f'"{sort}"' in APP_JS, f"the page offers sort '{sort}' but the script has no case for it"
    slider = re.search(r'<input type="range" id="minfree" min="(\d+)" max="(\d+)" step="(\d+)"', html)
    assert slider, "the free-spaces filter slider is missing"
    assert tuple(map(int, slider.groups())) == (0, 100, 5)
