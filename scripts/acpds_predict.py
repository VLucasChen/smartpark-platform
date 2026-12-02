"""Run the SmartPark model on every ACPDS image and save every box (conf >= 0.01) for later scoring.

Needs torch and ultralytics (requirements.txt). ACPDS is not in this repository: it is the
Action-Camera Parking Dataset (Marek, 2021, MIT), linked from github.com/martin-marek/parking-space-occupancy.

Usage: python scripts/acpds_predict.py MODEL_PT ACPDS_DIR OUT_JSON IMGSZ
"""
import json
import sys
import time
from pathlib import Path

import torch
from ultralytics import YOLO

model_pt, data_dir, out_json, imgsz = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3]), int(sys.argv[4])
torch.set_num_threads(4)
model = YOLO(model_pt)
names = model.names
ann = json.loads((data_dir / "annotations.json").read_text())
files = [f for split in ann.values() for f in split["file_names"]]

out = {}
t0 = time.time()
for i, f in enumerate(files):
    r = model.predict(str(data_dir / "images" / f), imgsz=imgsz, conf=0.01, verbose=False)[0]
    h, w = r.orig_shape
    out[f] = [{"cls": names[int(b.cls[0])], "conf": round(float(b.conf[0]), 4),
               "xyxy": [round(v, 5) for v in (b.xyxyn[0].tolist())]} for b in r.boxes]
    if i % 50 == 0:
        print(f"{i}/{len(files)} {time.time() - t0:.0f}s", flush=True)
out_json.write_text(json.dumps({"imgsz": imgsz, "model": model_pt, "names": names, "pred": out}))
print("done", len(out), f"{time.time() - t0:.0f}s")
