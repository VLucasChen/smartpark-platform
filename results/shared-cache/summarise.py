"""Per-configuration totals for the shared-cache GKE runs, from the raw files in each folder.

    python results/shared-cache/summarise.py > results/shared-cache/summary.txt

Capacity is not computed here; it comes from scripts/plot_results.py (see README.md). This adds what that script
does not report: how many images the detector ran per request, the shared-cache counters, Redis and pod CPU.
"""

import csv
import glob
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = ["local4", "shared4", "local8", "shared8"]
SHARED_KEYS = ["hits", "misses", "locks_won", "locks_lost", "waited_hits", "image_hits", "wait_gave_up", "errors"]


def read(path):
    with open(path) as fh:
        return fh.read().splitlines()


def millicores(v):
    return int(v.rstrip("m")) if v.endswith("m") else int(float(v) * 1000)


def main():
    for run in RUNS:
        d = os.path.join(HERE, run)
        history = glob.glob(os.path.join(d, "pods_*_stats_history.csv"))[0]
        rows = [r for r in csv.DictReader(read(history)) if r["Name"] == "Aggregated"]
        requests = int(rows[-1]["Total Request Count"])
        failures = int(rows[-1]["Total Failure Count"])

        # The counters in /api/ops/stats are totals since the pod started; the last sample of each pod is its total.
        last = {}
        for line in read(os.path.join(d, "podstats.jsonl")):
            sample = json.loads(line)
            last[sample["pod"]] = sample["stats"]
        images = [s["detector"]["total_images"] for s in last.values()]

        print(f"== {run}: {len(last)} pods")
        print(f"  requests {requests}, failed {failures} ({100 * failures / requests:.2f}%)")
        print(f"  detector images {sum(images)} (per pod {sorted(images)}), "
              f"{1000 * sum(images) / requests:.1f} per 1,000 requests")
        # annotate_inferences counts the images run for /api/annotate-carpark; the rest were run for rankings.
        pictures = sum(s["annotate_inferences"] for s in last.values())
        by_name = {r["Name"]: int(r["Request Count"]) for r in csv.DictReader(read(glob.glob(os.path.join(d, "pods_*_stats.csv"))[0]))}
        rankings, annotates = by_name["/api/find-carparks"], by_name["/api/annotate-carpark"]
        print(f"  ranking images {sum(images) - pictures} for {rankings} find-carparks requests "
              f"({1000 * (sum(images) - pictures) / rankings:.1f} per 1,000); picture images {pictures} for {annotates} "
              f"annotate-carpark requests ({1000 * pictures / annotates:.1f} per 1,000)")
        shared = [s.get("shared_cache", {}) for s in last.values()]
        if shared and shared[0].get("enabled"):
            print("  shared cache " + ", ".join(f"{k} {sum(s.get(k, 0) for s in shared)}" for k in SHARED_KEYS))
        pod_cpu = [millicores(r[2]) for r in csv.reader(read(os.path.join(d, "cpu.csv")))]
        print(f"  service pod CPU samples: mean {sum(pod_cpu) / len(pod_cpu):.0f}m, max {max(pod_cpu)}m")
        redis_cpu = [millicores(r[2]) for r in csv.reader(read(os.path.join(d, "redis_cpu.csv")))]
        if redis_cpu:
            print(f"  redis CPU samples: max {max(redis_cpu)}m of a 500m limit"
                  + ("" if shared[0].get("enabled") else " (running, not used by this configuration)"))


if __name__ == "__main__":
    main()
