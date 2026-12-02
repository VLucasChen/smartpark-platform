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
* Ingress class: GKE silently ignored an Ingress that named its class with `ingressClassName`.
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


def _experiment_docs() -> list[dict]:
    docs = []
    for path in sorted((K8S / "experiments").glob("*.yaml")):
        text = path.read_text()
        for key in ("IMAGE", "ASSETS_BASE_URL", "WORKERS", "PODS", "START", "STEP", "MAX", "STEP_SECONDS"):
            text = text.replace("${" + key + "}", "1" if key not in ("IMAGE", "ASSETS_BASE_URL") else "x")
        docs.extend(d for d in yaml.safe_load_all(text) if d)
    return docs


def _pod_spec(doc: dict) -> dict:
    return doc["spec"]["template"]["spec"] if doc["kind"] == "Deployment" else doc["spec"]


def test_the_load_generator_never_shares_a_node_with_the_service():
    """A generator on a service node would take CPU from the pods it is measuring."""
    for doc in _experiment_docs():
        if doc["kind"] not in ("Deployment", "Pod") or not doc["metadata"]["name"].startswith("locust"):
            continue
        spec = _pod_spec(doc)
        assert spec["nodeSelector"] == {"cloud.google.com/gke-nodepool": "loadgen"}, doc["metadata"]["name"]
        assert {"key": "dedicated", "operator": "Equal", "value": "loadgen", "effect": "NoSchedule"} in spec["tolerations"]


def test_experiment_pods_are_pinned_and_guaranteed():
    for doc in _experiment_docs():
        if doc["kind"] not in ("Deployment", "Pod"):
            continue
        spec = _pod_spec(doc)
        for c in spec.get("initContainers", []) + spec["containers"]:
            image = c["image"]
            assert image == "x" or (":" in image and not image.endswith(":latest")), f"{c['name']}: unpinned {image}"
            r = c["resources"]
            assert r["requests"] == r["limits"], f"{doc['metadata']['name']}/{c['name']} is not Guaranteed QoS"


def test_ingress_names_its_class_in_a_way_gke_acts_on(objects):
    # An Ingress with spec.ingressClassName: gce is ignored when no IngressClass of that name exists,
    # and the GKE 1.36 cluster had none: the controller never built the load balancer and reported nothing.
    ing = objects[("Ingress", "smartpark-api")]
    assert ing["metadata"].get("annotations", {}).get("kubernetes.io/ingress.class") == "gce"
    assert "ingressClassName" not in ing["spec"]
