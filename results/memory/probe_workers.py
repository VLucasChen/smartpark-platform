"""Memory of one and of two model instances, for `inference_workers` in docs/DECISIONS.md.

Usage: python probe_workers.py <workers>
Prints the container's memory after importing torch and ultralytics, after loading and warming up each model
instance, and after every instance runs the 20 frames of an n=10 request in chunks of 6 at imgsz 448 at the
same time, which is what `inference_workers: 2` allows under load.
"""
import os
import sys
import threading

workers = int(sys.argv[1])


def cg_mib(name):
    try:
        with open(f"/sys/fs/cgroup/{name}") as fh:
            return int(fh.read().split()[0]) / 2**20
    except (OSError, ValueError):
        return float("nan")


LIMIT = cg_mib("memory.max")


def show(stage):
    cur, peak = cg_mib("memory.current"), cg_mib("memory.peak")
    print(f"  {stage:<34} current {cur:5.0f} MiB ({100 * cur / LIMIT:4.1f}%)  peak {peak:5.0f} MiB ({100 * peak / LIMIT:4.1f}%)",
          flush=True)


show("python started")
import torch  # noqa: E402
from PIL import Image  # noqa: E402
from ultralytics import YOLO  # noqa: E402

torch.set_num_threads(1)
show("torch and ultralytics imported")

models = []
for i in range(workers):
    m = YOLO("/models/model.pt", task="detect")
    m.predict(Image.new("RGB", (1280, 720), (90, 90, 90)), imgsz=448, conf=0.40, verbose=False)
    models.append(m)
    show(f"model {i + 1} loaded and warmed up")
torch.set_num_threads(1)

files = sorted(os.listdir("/data/images"))[:20]
images = [Image.open(f"/data/images/{f}").convert("RGB") for f in files]


def request(m):
    for i in range(0, 20, 6):
        m.predict(images[i:i + 6], imgsz=448, conf=0.40, verbose=False)


threads = [threading.Thread(target=request, args=(m,)) for m in models]
for t in threads:
    t.start()
for t in threads:
    t.join()
show(f"{workers} request(s) of 20 frames done")
