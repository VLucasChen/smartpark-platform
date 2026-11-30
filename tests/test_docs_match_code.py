"""The diagram and the docs state facts that the code decides; a test keeps them from drifting."""

import re
from pathlib import Path

from app.services.cache import TTLCache

ROOT = Path(__file__).resolve().parents[1]
WORDS = {2: "two", 3: "three", 4: "four", 5: "five", 6: "six", 7: "seven"}


def test_the_docs_say_how_many_caches_a_pod_has(client):
    svc = client.app.state.parking
    n = sum(isinstance(v, TTLCache) for v in vars(svc).values())
    assert n in WORDS
    for name in ("README.md", "docs/index.html", "docs/images/architecture.svg", "docs/RUNBOOK.md"):
        text = (ROOT / name).read_text().lower()
        others = [w for k, w in WORDS.items() if k != n and re.search(rf"\b{w} caches\b", text)]
        assert not others, f"{name} says '{others[0]} caches' but the code has {n}"
        assert re.search(rf"\b{WORDS[n]} caches\b", text), f"{name} should say '{WORDS[n]} caches'"


def test_the_diagram_has_a_box_for_every_cache():
    svg = (ROOT / "docs" / "images" / "architecture.svg").read_text()
    for box in ("Responses", "Counts", "Frames", "Annotated"):
        assert f">{box}<" in svg, f"the diagram has no '{box}' cache box"


def test_the_numbers_in_the_diagram_are_the_configured_defaults(client):
    s = client.app.state.settings.__class__(_env_file=None)
    svg = (ROOT / "docs" / "images" / "architecture.svg").read_text()
    assert f"at most {s.inference_queue_limit} in flight" in svg
    assert f"{s.request_timeout_seconds:.0f} s deadline" in svg
    assert f"batches of ≤ {s.max_batch_size}" in svg
    assert f"{s.cache_ttl_seconds:.0f} s" in svg and f"{s.user_cache_ttl_seconds:.0f} s per user" in svg
