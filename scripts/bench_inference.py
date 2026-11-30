#!/usr/bin/env python3
"""Compare inference backends for the car-park detector (PyTorch, ONNX Runtime, OpenVINO) on one CPU core.

Both backends run through the same ultralytics pipeline (letterbox, model, NMS), at the same
input size and confidence threshold, on the same images, with one intra-op thread each, which
is what a 1-vCPU pod gives the service. Reported per backend: milliseconds per image at batch 1
and at batch 6 (the service's chunk size), and how often the free and occupied counts agree with
the PyTorch result, because a faster model that changes the answer is not an optimisation.

Usage:
    python scripts/bench_inference.py --model pytorch=model.pt --model onnx-dynamic=model-448.onnx \
        --model onnx-static=model-448-static.onnx --model openvino=model_openvino_model/ \
        --images images/ --n 120 --imgsz 448 --conf 0.40 --out results/inference_backends.json

The first --model is the reference that the others' counts are compared with.
"""

import argparse
import json
import os
import platform
import statistics
import time
from pathlib import Path

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("MKL_NUM_THREADS", "1")


def pin_ort_threads(threads: int) -> None:
    """ultralytics opens ONNX sessions without options, so ONNX Runtime would size its thread
    pool to the host's cores, not the container's quota, and the kernel would throttle it.
    Inject one intra-op and one inter-op thread into every session it creates."""
    import onnxruntime as ort

    original = ort.InferenceSession

    def session(path, sess_options=None, *args, **kwargs):
        opts = sess_options or ort.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.inter_op_num_threads = threads
        return original(path, opts, *args, **kwargs)

    ort.InferenceSession = session


def counts(result) -> tuple[int, int]:
    cls = [int(c) for c in result.boxes.cls.tolist()]
    names = result.names
    empty = sum(1 for c in cls if names[c] == "empty")
    return empty, len(cls) - empty


def run(model, images, imgsz, conf, batch, pin=None) -> tuple[list[float], list[tuple[int, int]]]:
    per_image_ms, out = [], []
    for i in range(0, len(images), batch):
        chunk = images[i:i + batch]
        if pin:
            pin()
        t0 = time.perf_counter()
        res = model.predict(chunk if batch > 1 else chunk[0], imgsz=imgsz, conf=conf, verbose=False)
        ms = (time.perf_counter() - t0) * 1000
        per_image_ms += [ms / len(chunk)] * len(chunk)
        out += [counts(r) for r in res]
    return per_image_ms, out


def summary(ms: list[float]) -> dict:
    s = sorted(ms)
    return {"mean_ms": round(statistics.fmean(s), 1), "p50_ms": round(s[len(s) // 2], 1),
            "p95_ms": round(s[int(len(s) * 0.95) - 1], 1)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", action="append", required=True, metavar="NAME=PATH",
                    help="a backend to time; repeat it, the first one is the reference")
    ap.add_argument("--images", required=True)
    ap.add_argument("--n", type=int, default=120)
    ap.add_argument("--imgsz", type=int, default=448)
    ap.add_argument("--conf", type=float, default=0.40)
    ap.add_argument("--threads", type=int, default=1)
    ap.add_argument("--out", required=True)
    a = ap.parse_args()

    import torch
    from PIL import Image
    from ultralytics import YOLO

    pin_ort_threads(a.threads)
    files = sorted(Path(a.images).glob("*.jpg"))[: a.n]
    images = [Image.open(f).convert("RGB") for f in files]

    def pin_torch():
        # ultralytics resets the torch thread count during the first predict; re-assert it.
        if torch.get_num_threads() != a.threads:
            torch.set_num_threads(a.threads)

    report = {"host": platform.node(), "machine": platform.machine(), "processor": platform.processor(),
              "cpu_quota": Path("/sys/fs/cgroup/cpu.max").read_text().strip() if Path("/sys/fs/cgroup/cpu.max").exists() else None,
              "cpu_model": next((ln.split(":", 1)[1].strip() for ln in Path("/proc/cpuinfo").read_text().splitlines()
                                 if ln.startswith("model name")), None) if Path("/proc/cpuinfo").exists() else None,
              "images": len(images), "imgsz": a.imgsz, "conf": a.conf, "threads": a.threads,
              "versions": {"torch": torch.__version__}, "backends": {}}
    try:
        import onnxruntime as ort
        import ultralytics
        report["versions"].update(onnxruntime=ort.__version__, ultralytics=ultralytics.__version__)
    except ImportError:
        pass

    try:
        import openvino
        report["versions"]["openvino"] = openvino.__version__
    except ImportError:
        pass

    reference = None
    for spec in a.model:
        name, path = spec.split("=", 1)
        pin = pin_torch if path.endswith(".pt") else None
        model = YOLO(path, task="detect")
        run(model, images[:3], a.imgsz, a.conf, 1, pin)                 # warm-up, not timed
        b1_ms, b1_counts = run(model, images, a.imgsz, a.conf, 1, pin)
        entry = {"batch1": summary(b1_ms)}
        try:
            b6_ms, _ = run(model, images, a.imgsz, a.conf, 6, pin)
            entry["batch6"] = summary(b6_ms)
        except Exception as exc:                  # noqa: BLE001 - a static-shape export takes batch 1 only
            entry["batch6"] = f"not supported: {type(exc).__name__}"
        if reference is None:
            reference = b1_counts
            entry["torch_threads_after_run"] = torch.get_num_threads()
        else:
            same = sum(1 for x, y in zip(b1_counts, reference, strict=True) if x == y)
            free_diff = [abs(x[0] - y[0]) for x, y in zip(b1_counts, reference, strict=True)]
            occ_diff = [abs(x[1] - y[1]) for x, y in zip(b1_counts, reference, strict=True)]
            entry["agreement"] = {"identical_counts_pct": round(100 * same / len(reference), 1),
                                  "mean_abs_free_diff": round(statistics.fmean(free_diff), 3),
                                  "max_abs_free_diff": max(free_diff),
                                  "mean_abs_occupied_diff": round(statistics.fmean(occ_diff), 3),
                                  "max_abs_occupied_diff": max(occ_diff)}
        report["backends"][name] = entry
        print(name, json.dumps(entry), flush=True)

    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps(report, indent=2) + "\n")
    print("wrote", a.out)


if __name__ == "__main__":
    main()
