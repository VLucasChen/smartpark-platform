"""Summarise results/shared-cache-local: images run through the model per container, and what Locust saw."""

import csv
import json
import sys
from pathlib import Path

out = Path(sys.argv[1] if len(sys.argv) > 1 else "results/shared-cache-local")
print(f"{'run':8} {'images':>7} {'annotate':>9} {'ranking':>8} {'per pod':>18} {'requests':>9} "
      f"{'failed':>7} {'req/s':>7} {'avg ms':>7}  shared cache")
for label in ("local", "shared", "outage"):
    try:
        start = json.loads((out / f"{label}_start.json").read_text())
        end = json.loads((out / f"{label}_end.json").read_text())
    except FileNotFoundError:
        continue
    per_pod = [end[p]["images"] - start[p]["images"] for p in sorted(end)]
    annotate = sum(end[p]["annotate_images"] - start[p]["annotate_images"] for p in end)
    with open(out / f"{label}_stats.csv") as f:
        agg = next(r for r in csv.DictReader(f) if r["Name"] == "Aggregated")
    shared = {k: sum(end[p]["shared_cache"].get(k, 0) for p in end)
              for k in ("hits", "locks_won", "locks_lost", "waited_hits", "wait_gave_up", "errors")}
    shared_txt = "off" if not end["pod-1"]["shared_cache"].get("enabled") else \
        " ".join(f"{k}={v}" for k, v in shared.items())
    print(f"{label:8} {sum(per_pod):>7} {annotate:>9} {sum(per_pod) - annotate:>8} {str(per_pod):>18} "
          f"{agg['Request Count']:>9} {agg['Failure Count']:>7} {float(agg['Requests/s']):>7.2f} "
          f"{float(agg['Average Response Time']):>7.0f}  {shared_txt}")
