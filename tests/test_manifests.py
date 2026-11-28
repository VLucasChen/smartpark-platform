"""Invariants of the Kubernetes manifests, checked without a cluster.

Each one guards something that was actually got wrong once and cost real time:

* QoS: a Pod is Guaranteed only if EVERY container, init containers included, has requests equal
  to limits. The init container was 100m/64Mi against 500m/128Mi, which silently demoted the
  whole Pod to Burstable and let the scheduler pack it as if it needed less than it could use.
* Coverage: an earlier CI step validated 3 of the 9 objects, because the files were concatenated
  without `---` separators and only the first document of each was read. Everything here parses
  every document in every file.
* Wiring: the peer-discovery ConfigMap value must name a Service that exists, or the active-users count would
  quietly fall back to counting one pod.
"""

import pathlib

import pytest
import yaml

K8S = pathlib.Path(__file__).resolve().parent.parent / "k8s"


def _load_all() -> list[dict]:
    docs = []
    for path in sorted(K8S.glob("*.yaml")):
        text = path.read_text().replace("${IMAGE}", "img:test").replace("${ASSETS_BUCKET}", "bucket")
        docs.extend(d for d in yaml.safe_load_all(text) if d)
    return docs


@pytest.fixture(scope="module")
def objects() -> dict[tuple[str, str], dict]:
    return {(d["kind"], d["metadata"]["name"]): d for d in _load_all()}


def test_every_document_in_every_file_is_loaded():
    expected = sum(p.read_text().count("\nkind:") + p.read_text().startswith("kind:")
                   for p in K8S.glob("*.yaml"))
    assert len(_load_all()) == expected


def test_pod_is_guaranteed_qos(objects):
    spec = objects[("Deployment", "smartpark-api")]["spec"]["template"]["spec"]
    containers = spec["containers"] + spec.get("initContainers", [])
    assert containers, "no containers found"
    for c in containers:
        res = c.get("resources", {})
        assert res.get("requests") and res.get("limits"), f"{c['name']}: requests and limits must both be set"
        assert res["requests"] == res["limits"], f"{c['name']}: requests != limits demotes the Pod to Burstable"


def test_probes_split_liveness_from_readiness(objects):
    api = objects[("Deployment", "smartpark-api")]["spec"]["template"]["spec"]["containers"][0]
    assert api["livenessProbe"]["httpGet"]["path"] == "/healthz"   # shallow: a slow pod must not restart
    assert api["readinessProbe"]["httpGet"]["path"] == "/readyz"   # deep: gates traffic
    assert "startupProbe" in api                                   # the model takes a while to load


def test_rolling_update_never_reduces_capacity(objects):
    strategy = objects[("Deployment", "smartpark-api")]["spec"]["strategy"]["rollingUpdate"]
    assert strategy["maxUnavailable"] == 0


def test_selectors_match_the_pod_labels(objects):
    labels = objects[("Deployment", "smartpark-api")]["spec"]["template"]["metadata"]["labels"]
    for key in [("Service", "smartpark-api"), ("Service", "smartpark-api-peers"),
                ("PodDisruptionBudget", "smartpark-api")]:
        sel = objects[key]["spec"].get("selector")
        sel = sel.get("matchLabels", sel)
        assert sel.items() <= labels.items(), f"{key} selects pods that do not exist"


def test_the_hpa_targets_the_deployment_and_respects_the_node_packing(objects):
    hpa = objects[("HorizontalPodAutoscaler", "smartpark-api")]["spec"]
    assert hpa["scaleTargetRef"]["name"] == "smartpark-api"
    assert hpa["minReplicas"] >= 1
    assert hpa["maxReplicas"] <= 9          # three e2-standard-4 nodes fit three 1-vCPU pods each


def test_peer_discovery_names_a_headless_service_that_exists(objects):
    cm = objects[("ConfigMap", "smartpark-config")]["data"]
    peers = objects[("Service", "smartpark-api-peers")]
    assert peers["spec"]["clusterIP"] == "None"
    assert cm["SMARTPARK_PEER_SERVICE"].split(".")[0] == peers["metadata"]["name"]
