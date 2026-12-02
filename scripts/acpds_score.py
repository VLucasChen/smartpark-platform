"""Score saved predictions against ACPDS ground truth.

Each annotated space is a quadrilateral; it is compared with predicted boxes through its axis-aligned
bounding box. Matching is one-to-one, greedy by IoU, highest first, above an IoU threshold.

The default threshold, 0.40, is the one the service runs with. See docs/EVALUATION.md.

With CSV_OUT it also writes one row per image, which is what results/evaluation/ holds.

Usage: python scripts/acpds_score.py ACPDS_DIR PRED_JSON [CONF] [IOU] [CSV_OUT]
"""
import csv
import json
import statistics as st
import sys
from pathlib import Path

data_dir, pred_path = Path(sys.argv[1]), Path(sys.argv[2])
conf = float(sys.argv[3]) if len(sys.argv) > 3 else 0.40
iou_thr = float(sys.argv[4]) if len(sys.argv) > 4 else 0.3
csv_out = Path(sys.argv[5]) if len(sys.argv) > 5 else None
rows = []
ann = json.loads((data_dir / "annotations.json").read_text())
P = json.loads(pred_path.read_text())


def iou(a, b):
    ix = max(0.0, min(a[2], b[2]) - max(a[0], b[0]))
    iy = max(0.0, min(a[3], b[3]) - max(a[1], b[1]))
    inter = ix * iy
    union = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / union if union > 0 else 0.0


tp = fp = fn = tn = 0          # "positive" = occupied, over matched spaces
missed = extra = total_gt = 0
missed_occ = 0
free_err, free_abs, free_rel = [], [], []
for split in ann.values():
    for f, rois, occ in zip(split["file_names"], split["rois_list"], split["occupancy_list"], strict=True):
        gt = [([min(p[0] for p in q), min(p[1] for p in q), max(p[0] for p in q), max(p[1] for p in q)], o)
              for q, o in zip(rois, occ, strict=True)]
        pr = [p for p in P["pred"][f] if p["conf"] >= conf]
        total_gt += len(gt)
        pairs = sorted(((iou(g[0], p["xyxy"]), gi, pi) for gi, g in enumerate(gt) for pi, p in enumerate(pr)),
                       reverse=True)
        used_g, used_p = set(), set()
        correct = 0
        for v, gi, pi in pairs:
            if v < iou_thr:
                break
            if gi in used_g or pi in used_p:
                continue
            used_g.add(gi)
            used_p.add(pi)
            g_occ, p_occ = gt[gi][1], pr[pi]["cls"] == "occupied"
            tp += g_occ and p_occ
            fn += g_occ and not p_occ
            fp += (not g_occ) and p_occ
            tn += (not g_occ) and not p_occ
            correct += g_occ == p_occ
        missed += len(gt) - len(used_g)
        missed_occ += sum(1 for gi, g in enumerate(gt) if gi not in used_g and g[1])
        extra += len(pr) - len(used_p)
        # What the service would report: every "empty" box counts as a free space.
        true_free = sum(1 for _, o in gt if not o)
        pred_free = sum(1 for p in pr if p["cls"] == "empty")
        free_err.append(pred_free - true_free)
        free_abs.append(abs(pred_free - true_free))
        if true_free:
            free_rel.append(abs(pred_free - true_free) / true_free)
        rows.append({"image": f, "spaces": len(gt), "occupied": sum(1 for _, o in gt if o), "true_free": true_free,
                     "boxes": len(pr), "matched": len(used_g), "matched_correct": correct, "reported_free": pred_free})

matched = tp + fp + fn + tn


def pct(a, b):
    return f"{100 * a / b:.1f}%" if b else "n/a"


print(f"imgsz {P['imgsz']}  conf>={conf}  IoU>={iou_thr}  images {len(free_abs)}  spaces {total_gt}")
print(f"  matched spaces      {matched} ({pct(matched, total_gt)});  missed {missed} "
      f"({missed_occ} of them occupied);  unmatched boxes {extra}")
print(f"  on matched spaces:  accuracy {pct(tp + tn, matched)}  "
      f"occupied precision {pct(tp, tp + fp)} recall {pct(tp, tp + fn)}  "
      f"empty precision {pct(tn, tn + fn)} recall {pct(tn, tn + fp)}")
print(f"  end to end (missed counts as wrong): {pct(tp + tn, total_gt)}")
print(f"  free count per image: MAE {st.mean(free_abs):.1f}  median abs {st.median(free_abs):.0f}  "
      f"mean signed {st.mean(free_err):+.1f}  mean relative {100 * st.mean(free_rel):.0f}%")
n_boxes = [sum(1 for p in v if p["conf"] >= conf) for v in P["pred"].values()]
print(f"  boxes per image {st.mean(n_boxes):.2f}; images with no box {n_boxes.count(0)} of {len(n_boxes)}")

if csv_out:
    with csv_out.open("w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    print(f"  wrote {len(rows)} rows to {csv_out}")
