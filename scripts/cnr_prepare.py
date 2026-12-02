"""Turn a CNR-EXT sample into the layout the ACPDS scripts read: images/ plus annotations.json.

CNR-EXT (Amato et al., 2017, ODbL v1.0, cnrpark.it) is not in this repository. It needs the full-frame
archive (CNR-EXT_FULL_IMAGE_1000x750.tar, which includes camera1.csv to camera9.csv) and CNRPark+EXT.csv.

Each labelled space becomes a rectangle in normalised coordinates. The CSV boxes are the fixed 240 x 240 squares
the dataset's patches were cut from, in 2592 x 1944 pixels, so they are looser than the painted bay.

Usage: python scripts/cnr_prepare.py CNR_DIR OUT_DIR [FRAMES_PER_CAMERA]
"""
import csv
import json
import random
import shutil
import sys
from collections import defaultdict
from pathlib import Path

src, out = Path(sys.argv[1]), Path(sys.argv[2])
per_camera = int(sys.argv[3]) if len(sys.argv) > 3 else 30
FULL_W, FULL_H = 2592, 1944

boxes = {}
for cam in range(1, 10):
    with open(src / f"camera{cam}.csv") as fh:
        boxes[cam] = {int(r["SlotId"]): tuple(int(r[k]) for k in ("X", "Y", "W", "H")) for r in csv.DictReader(fh)}

labels = defaultdict(dict)          # (camera, "YYYY-MM-DD_HHMM") -> {slot: occupied}
with open(src / "CNRPark+EXT.csv") as fh:
    for r in csv.DictReader(fh):
        if r["image_url"].startswith("CNR-EXT"):
            labels[(int(r["camera"]), r["datetime"].replace(".", ""))][int(r["slot_id"])] = r["occupancy"] == "1"

frames = defaultdict(list)          # camera -> [(path, key)]
for p in sorted((src / "FULL_IMAGE_1000x750").rglob("*.jpg")):
    cam = int(p.parent.name.removeprefix("camera"))
    key = (cam, p.stem)
    if labels.get(key):
        frames[cam].append((p, key))

rng = random.Random(0)
(out / "images").mkdir(parents=True, exist_ok=True)
names, rois_list, occ_list = [], [], []
for cam in sorted(frames):
    for p, key in rng.sample(frames[cam], min(per_camera, len(frames[cam]))):
        rois, occ = [], []
        for slot, busy in sorted(labels[key].items()):
            if slot not in boxes[cam]:
                continue
            x, y, w, h = boxes[cam][slot]
            x0, y0, x1, y1 = x / FULL_W, y / FULL_H, (x + w) / FULL_W, (y + h) / FULL_H
            rois.append([[x0, y0], [x1, y0], [x1, y1], [x0, y1]])
            occ.append(busy)
        name = f"cam{cam}_{p.parent.parent.parent.name}_{p.stem}.jpg"
        shutil.copyfile(p, out / "images" / name)
        names.append(name)
        rois_list.append(rois)
        occ_list.append(occ)

(out / "annotations.json").write_text(json.dumps(
    {"sample": {"file_names": names, "rois_list": rois_list, "occupancy_list": occ_list}}))
print(f"{len(names)} frames, {sum(map(len, rois_list))} spaces, {sum(map(sum, occ_list))} occupied")
