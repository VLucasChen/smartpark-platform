"""The API reference is part of the product: it has to say what each call does and show an example."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CODE = re.compile(r"\b(?:CORE-API|OPS-API|OPS-REQ)-\d\b")


def _operations(spec):
    for path, item in spec["paths"].items():
        for method, op in item.items():
            yield path, method, op


def test_no_internal_requirement_ids_in_the_published_reference(client):
    spec = str(client.app.openapi())
    assert not CODE.findall(spec), "the reference should not expose internal requirement ids"
    for f in [*ROOT.joinpath("app").rglob("*.py"), *ROOT.joinpath("app", "static").glob("*"), ROOT / "README.md",
              *ROOT.joinpath("k8s").glob("*.yaml"), *ROOT.joinpath("docs").glob("*.md"), ROOT / "docs" / "index.html",
              *ROOT.joinpath("tests").glob("test_[!a]*.py"), ROOT / "tests" / "test_api.py"]:
        assert not CODE.findall(f.read_text()), f"{f.relative_to(ROOT)} still carries an internal requirement id"


def test_every_operation_has_a_summary_a_description_and_a_known_tag(client):
    spec = client.app.openapi()
    declared = {t["name"] for t in spec["tags"]}
    assert declared == {"Car parks", "Camera", "Operations", "Health"}
    for path, _method, op in _operations(spec):
        assert op.get("summary") and not op["summary"].endswith(("Get", "Carparks")), (path, "summary")
        assert op.get("description"), (path, "has no description")
        assert set(op["tags"]) <= declared, (path, "uses an undeclared tag")


def test_the_main_calls_carry_request_and_response_examples(client):
    spec = client.app.openapi()
    find = spec["paths"]["/api/find-carparks"]["get"]
    names = {p["name"]: p for p in find["parameters"]}
    assert names["uuid"]["schema"].get("examples") or names["uuid"].get("examples")
    assert names["n"]["description"]
    ok = spec["components"]["schemas"]["FindCarparksResponse"]
    assert ok.get("example", {}).get("results"), "the success response needs a full example"
    for code in ("422", "502", "503", "504"):
        body = find["responses"][code]["content"]["application/json"]
        assert body.get("example", {}).get("msg"), f"{code} needs an example body"
    assert "Retry-After" in find["responses"]["503"]["headers"]


def test_every_schema_field_is_described(client):
    schemas = client.app.openapi()["components"]["schemas"]
    for name in ("CarParkResult", "FindCarparksResponse", "AnnotateResponse", "CarParkStatus",
                 "CarParkListResponse", "ActiveUsersResponse", "ErrorResponse", "TakePhotoResponse"):
        for field, prop in schemas[name]["properties"].items():
            assert prop.get("description"), f"{name}.{field} has no description"


def test_the_reference_page_is_served_and_pinned(client):
    r = client.get("/reference")
    assert r.status_code == 200 and "/openapi.json" in r.text
    # A pinned version, never "latest": the page must not change under a deployed service.
    assert re.search(r"@scalar/api-reference@\d+\.\d+\.\d+/", r.text)
    assert client.get("/docs").status_code == 200, "Swagger UI stays available for trying calls"
