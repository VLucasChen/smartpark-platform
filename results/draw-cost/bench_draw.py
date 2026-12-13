"""Time an inference against what annotating adds (drawing, JPEG, base64), as app/services/detector.py does.

Usage: python bench_draw.py MODEL_PATH IMAGES_DIR. Run in the service image with one CPU (results/draw-cost/README.md).
"""
import base64
import glob
import io
import os
import statistics
import sys
import time

import torch
from PIL import Image
from ultralytics import YOLO

IMGSZ, CONF, QUALITY = 448, 0.40, 80          # the deployed values (k8s/configmap.yaml, app/config.py)


def q(xs, p):
    return sorted(xs)[int(p * (len(xs) - 1))]


torch.set_num_threads(1)
model = YOLO(sys.argv[1], task="detect")
paths = sorted(glob.glob(sys.argv[2] + "/**/*.jpg", recursive=True))
imgs = [Image.open(p).convert("RGB") for p in paths[:30]]
print("photos found", len(paths), "used", len(imgs), "sizes", sorted({i.size for i in imgs}))
print("torch threads", torch.get_num_threads(), "cpus visible", os.cpu_count())
for _ in range(3):                                           # warm-up
    model.predict(imgs[0], imgsz=IMGSZ, conf=CONF, verbose=False)
inf, draw, sizes = [], [], []
for _ in range(2):
    for im in imgs:
        t = time.perf_counter()
        r = model.predict(im, imgsz=IMGSZ, conf=CONF, verbose=False)[0]
        inf.append((time.perf_counter() - t) * 1000)
        t = time.perf_counter()
        rgb = r.plot()[:, :, ::-1]                           # ultralytics returns BGR
        buf = io.BytesIO()
        Image.fromarray(rgb).save(buf, format="JPEG", quality=QUALITY)
        b = base64.b64encode(buf.getvalue())
        draw.append((time.perf_counter() - t) * 1000)
        sizes.append(len(b))
mi, md = statistics.median(inf), statistics.median(draw)
print(f"RESULT n={len(inf)} inference median {mi:.0f} ms p10 {q(inf, .1):.0f} p90 {q(inf, .9):.0f}")
print(f"RESULT draw+jpeg+b64 median {md:.1f} ms p10 {q(draw, .1):.1f} p90 {q(draw, .9):.1f} "
      f"({md / mi * 100:.1f}% of inference)")
print(f"RESULT b64 size median {statistics.median(sizes) / 1024:.0f} KB")
