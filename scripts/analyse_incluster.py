#!/usr/bin/env python3
"""Per-pod evidence for the in-cluster benchmark: is the load spread evenly, how hard is each pod
working, how much detector work does each pod repeat, and was the load generator ever the limit.

Reads, for each configuration N in results/incluster/:
  pods_N_stats_history.csv   Locust's history, used to map a timestamp to the load step
  pods_N_podstats.jsonl      one /api/ops/stats snapshot per service pod per step
  pods_N_cpu.csv             kubectl top for the service pods, per step
  pods_N_loadgen_cpu.csv     kubectl top for the load workers, per step
and writes results/incluster/per_pod.md.

Usage: python scripts/analyse_incluster.py [results/incluster]
"""

import csv
import json
import statistics
import sys
from collections import defaultdict
from pathlib import Path

DIR = Path(sys.argv[1] if len(sys.argv) > 1 else "results/incluster")
WORKER_CPU_LIMIT_M = 1000


def users_at(history: list[tuple[float, int]], ts: float) -> int | None:
    """The user count in force at a timestamp, from Locust's history rows."""
    last = None
    for t, users in history:
        if t > ts:
            break
        last = users
    return last


def millicores(value: str) -> int:
    return int(value[:-1]) if value.endswith("m") else int(float(value) * 1000)


def cv(values: list[float]) -> float:
    """Coefficient of variation: 0 is a perfectly even spread."""
    m = statistics.fmean(values)
    return statistics.pstdev(values) / m if m else 0.0


def main() -> None:
    out = ["# Per-pod evidence, in-cluster benchmark", "",
           "One row per load step and configuration. `spread` is the coefficient of variation of the pods'",
           "request counts in the step (0 = perfectly even). `images` is detector images per pod in the step,",
           "the work each pod does for itself because caches are per pod. `worker CPU` is the busiest load",
           "worker; above 70% of its one-CPU limit the generator may be the limit, not the service.",
           "",
           "A pod whose detector counter went backwards between two samples had restarted; it is counted under",
           "`restarted` and left out of that step's image range, because work before the restart is lost.",
           "Samples taken after Locust's last record, when no load was running, are not shown.", ""]
    for hist in sorted(DIR.glob("pods_*_stats_history.csv"), key=lambda p: int(p.name.split("_")[1])):
        pods = int(hist.name.split("_")[1])
        with hist.open() as fh:
            history = [(float(r["Timestamp"]), int(r["User Count"] or 0))
                       for r in csv.DictReader(fh) if r["Name"] == "Aggregated"]

        snaps = defaultdict(list)                     # ts -> [(pod, requests, total_images, hit_rate)]
        stats_file = DIR / f"pods_{pods}_podstats.jsonl"
        if stats_file.exists():
            for line in stats_file.read_text().splitlines():
                try:
                    d = json.loads(line)
                except json.JSONDecodeError:
                    continue
                s = d["stats"]
                snaps[d["ts"]].append((d["pod"], d["requests_in_step"], s["detector"].get("total_images", 0),
                                       s["detection_cache"]["hit_rate"], s.get("requests_shed", 0)))
        cpu = defaultdict(list)
        for name, sink in ((f"pods_{pods}_cpu.csv", cpu),):
            f = DIR / name
            if f.exists():
                for row in csv.reader(f.open()):
                    if len(row) >= 3 and row[2].endswith("m"):
                        sink[float(row[0])].append(millicores(row[2]))
        gen = defaultdict(list)
        f = DIR / f"pods_{pods}_loadgen_cpu.csv"
        if f.exists():
            for row in csv.reader(f.open()):
                if len(row) >= 3 and row[2].endswith("m"):
                    gen[float(row[0])].append(millicores(row[2]))

        out += [f"## {pods} pod(s)", "",
                "| Users | Requests per pod (min / max) | Spread | Images per pod in step (min / max) | Detection hit rate (min / max) | Service CPU per pod (min / max) | Busiest worker CPU | Restarted |",
                "|---|---|---|---|---|---|---|---|"]
        prev_images: dict[str, int] = {}
        last_record = history[-1][0] if history else 0.0
        for ts in sorted(snaps):
            rows = snaps[ts]
            users = users_at(history, ts)
            images, restarted = [], 0
            for pod, _, total, _, _ in rows:
                if total < prev_images.get(pod, 0):
                    restarted += 1                    # the counter restarted with the process
                else:
                    images.append(total - prev_images.get(pod, 0))
                prev_images[pod] = total
            if not users or ts > last_record:
                continue                              # no load was running at this sample
            reqs = [r[1] for r in rows]
            hits = [r[3] for r in rows]
            c = cpu.get(ts, [])
            g = gen.get(ts, [])
            busiest = max(g) if g else None
            flag = " (generator near its limit)" if busiest and busiest > 0.7 * WORKER_CPU_LIMIT_M else ""
            out.append(
                f"| {users} | {min(reqs)} / {max(reqs)} | {cv(reqs):.2f} | "
                + (f"{min(images)} / {max(images)}" if images else "n/a") + " | "
                + f"{min(hits):.0%} / {max(hits):.0%} | "
                + (f"{min(c)}m / {max(c)}m" if c else "n/a") + " | "
                + (f"{busiest}m{flag}" if busiest is not None else "n/a") + f" | {restarted or ''} |")
        out.append("")
    (DIR / "per_pod.md").write_text("\n".join(out) + "\n")
    print("\n".join(out))


if __name__ == "__main__":
    main()
