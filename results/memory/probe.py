"""Peak memory of one inference pass, the way app/services/detector.py runs it.

Usage: python probe.py <imgsz> <chunk> [walk]
  chunk: images per model.predict() call over 20 camera frames (an n=10 request)
  walk:  instead, one pass at each batch size 2,4,...,20 in this one process, printing as it goes
"""
import os
import sys

import torch
from PIL import Image
from ultralytics import YOLO

imgsz, chunk = int(sys.argv[1]), int(sys.argv[2])
walk = len(sys.argv) > 3


def cg_mib(name):
    try:
        return int(open(f"/sys/fs/cgroup/{name}").read().split()[0]) / 2**20
    except (OSError, ValueError):
        return float("nan")


def hwm_mib():
    with open("/proc/self/status") as fh:
        for line in fh:
            if line.startswith("VmHWM"):
                return int(line.split()[1]) / 1024
    return float("nan")


limit = cg_mib("memory.max")
torch.set_num_threads(1)
model = YOLO("/models/model.pt", task="detect")
model.predict(Image.new("RGB", (1280, 720), (90, 90, 90)), imgsz=imgsz, conf=0.40, verbose=False)
torch.set_num_threads(1)                      # ultralytics resets it on the first predict
files = sorted(os.listdir("/data/images"))[:20]
images = [Image.open(f"/data/images/{f}").convert("RGB") for f in files]
print(f"imgsz={imgsz} frame={images[0].size} limit={limit:.0f}MiB after_warmup: cgroup_peak={cg_mib('memory.peak'):.0f} rss_hwm={hwm_mib():.0f}", flush=True)

if walk:
    for b in range(2, 21, 2):
        model.predict(images[:b], imgsz=imgsz, conf=0.40, verbose=False)
        print(f"  batch {b:2d}: cgroup_peak={cg_mib('memory.peak'):.0f} MiB ({100*cg_mib('memory.peak')/limit:.1f}%) rss_hwm={hwm_mib():.0f}", flush=True)
else:
    n = 0
    for i in range(0, 20, chunk):
        n += len(model.predict(images[i:i + chunk], imgsz=imgsz, conf=0.40, verbose=False))
    print(f"  chunk {chunk:2d}: {n} results, cgroup_peak={cg_mib('memory.peak'):.0f} MiB ({100*cg_mib('memory.peak')/limit:.1f}%) rss_hwm={hwm_mib():.0f}", flush=True)
