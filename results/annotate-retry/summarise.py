"""Per-configuration totals for the annotate-retry GKE runs, from the raw files in each folder.

    python results/annotate-retry/summarise.py > results/annotate-retry/summary.txt

Capacity is not computed here; it comes from scripts/plot_results.py (see README.md). This adds what that script
does not report: how many images the detector ran per request, the shared-cache counters, Redis and pod CPU.

The pod counters (from /api/ops/stats, sampled every 120 s) do not cover the whole run, for two reasons:
- a sample is taken by `kubectl exec` into the pod, and under load some were missed, so a pod's last sample can
  come minutes before the end of the run;
- a container restart sets the counters back to zero, and what the old container did after its last sample is lost.
So every ratio here is over the same window as its counters. Each container's counters run from its start (the
start of the run, or its restart, seen as uptime going down) to its last sample. The requests over that window
are Locust's, read from the stats history at those two times and divided by the number of pods, which assumes the
pods shared the load evenly; they did not, within about a third. A sample's time is the start of its sampling
round, up to about 30 s before the pod was read. So the ratios are rough estimates. `coverage` is the share of
Locust's requests that falls inside the windows.
"""

import bisect
import csv
import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
RUNS = ["locked8", "retry8"]
SHARED_KEYS = ["hits", "misses", "locks_won", "locks_lost", "waited_hits", "image_hits", "wait_gave_up",
               "image_waited_hits", "image_wait_gave_up", "errors"]
ENDPOINTS = {"all": "Aggregated", "rankings": "/api/find-carparks", "pictures": "/api/annotate-carpark"}


def read(path):
    with open(path) as fh:
        return fh.read().splitlines()


def millicores(v):
    return int(v.rstrip("m")) if v.endswith("m") else int(float(v) * 1000)


def flatten(stats):
    out = {
        "images": stats["detector"]["total_images"],
        "annotate_inferences": stats["annotate_inferences"],
        "annotate_joined": stats.get("annotate_joined", 0),
        "annotate_retried": stats.get("annotate_retried", 0),
        "requests_shed": stats["requests_shed"],
    }
    for k in SHARED_KEYS:
        out["shared_" + k] = stats.get("shared_cache", {}).get(k, 0)
    return out


class Cumulative:
    """Locust's cumulative request count for one endpoint, at any time."""

    def __init__(self, rows, name):
        pts = [(int(r["Timestamp"]), int(r["Total Request Count"])) for r in rows if r["Name"] == name]
        self.ts, self.n = [p[0] for p in pts], [p[1] for p in pts]

    def at(self, t):
        i = bisect.bisect_right(self.ts, t)
        return self.n[i - 1] if i else 0

    def total(self):
        return self.n[-1]


def containers(path, run_start):
    """One window per container: from its start to its last sample, with its counters at that sample."""
    done, current = [], {}
    for line in read(path):
        sample = json.loads(line)
        pod, stats, ts = sample["pod"], sample["stats"], sample["ts"]
        prev = current.get(pod)
        if prev is None:
            start = run_start                                   # every pod was restarted just before the run
        elif stats["uptime_seconds"] < prev["uptime"]:          # this pod's container restarted
            done.append(prev)
            start = ts - stats["uptime_seconds"]
        else:
            start = prev["start"]
        current[pod] = {"pod": pod, "start": start, "last": ts, "uptime": stats["uptime_seconds"],
                        "counters": flatten(stats), "enabled": stats.get("shared_cache", {}).get("enabled", False)}
    return done + list(current.values())


def main(runs=RUNS, here=HERE):
    for run in runs:
        d = os.path.join(here, run)
        rows = list(csv.DictReader(read(glob.glob(os.path.join(d, "pods_*_stats_history.csv"))[0])))
        loaded = [int(r["Timestamp"]) for r in rows if r["Name"] == "Aggregated" and int(r["User Count"]) > 0]
        run_start, run_end = loaded[0], loaded[-1]
        cum = {k: Cumulative(rows, v) for k, v in ENDPOINTS.items()}
        conts = containers(os.path.join(d, "podstats.jsonl"), run_start)
        pods = len({c["pod"] for c in conts})
        restarts = len(conts) - pods

        def total(k, conts=conts):
            return sum(c["counters"][k] for c in conts)

        def window(k, cum=cum, conts=conts, pods=pods):     # requests inside the containers' windows
            return sum(cum[k].at(c["last"]) - cum[k].at(c["start"]) for c in conts) / pods

        failures = [r for r in rows if r["Name"] == "Aggregated"][-1]
        print(f"== {run}: {pods} pods, {restarts} restarts seen in the samples")
        print(f"  requests {cum['all'].total()}, failed {int(failures['Total Failure Count'])} "
              f"({100 * int(failures['Total Failure Count']) / cum['all'].total():.2f}%)")
        gaps = sorted(run_end - c["last"] for c in conts if c["last"] < run_end)
        print(f"  coverage of the pod counters {100 * window('all') / cum['all'].total():.0f}% of requests "
              f"(containers whose last sample came before the end of the run, s before it: {gaps or 'none'})")
        images, pictures = total("images"), total("annotate_inferences")
        print(f"  detector images {images}, {1000 * images / window('all'):.1f} per 1,000 requests in the window")
        print(f"  ranking images {images - pictures}, {1000 * (images - pictures) / window('rankings'):.1f} per 1,000 "
              f"find-carparks requests; picture images {pictures}, {1000 * pictures / window('pictures'):.1f} per "
              f"1,000 annotate-carpark requests; pictures {100 * pictures / images:.0f}% of the images run")
        print(f"  picture requests that joined one in flight on the same pod {total('annotate_joined')}, "
              f"{1000 * total('annotate_joined') / window('pictures'):.0f} per 1,000 picture requests; "
              f"retried after the one they joined failed at the camera {total('annotate_retried')}")
        print(f"  requests shed by the pods {total('requests_shed')}")
        if any(c["enabled"] for c in conts):
            print("  shared cache " + ", ".join(f"{k} {total('shared_' + k)}" for k in SHARED_KEYS))
        pod_cpu = [millicores(r[2]) for r in csv.reader(read(os.path.join(d, "cpu.csv")))]
        print(f"  service pod CPU samples: mean {sum(pod_cpu) / len(pod_cpu):.0f}m, max {max(pod_cpu)}m")
        redis_cpu = [millicores(r[2]) for r in csv.reader(read(os.path.join(d, "redis_cpu.csv")))]
        if redis_cpu:
            print(f"  redis CPU samples: max {max(redis_cpu)}m of a 500m limit")


if __name__ == "__main__":
    main(sys.argv[1:] or RUNS)
