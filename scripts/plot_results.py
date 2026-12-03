#!/usr/bin/env python3
"""Turn Locust CSVs from scripts/05_benchmark.sh into the results table and plots.

Reads results/pods_<N>_stats_history.csv (one per replica count) and produces:
  results/results_table.md        – max sustainable users + avg latency per configuration
  results/plot_latency_vs_users.png   – avg latency vs concurrent users, one line per pod count
  results/plot_latency_grid.png       – average latency per replica count x load
  results/plot_p95_vs_users.png        – worst sampled p95 vs concurrent users
  results/plot_throughput_vs_users.png – requests/s vs concurrent users, one line per pod count
  results/plot_scaling.png        – max users & throughput vs pods (scaling efficiency)

"Highest step meeting SLO" = the largest user level whose failure ratio <= MAX_FAIL and
whose average response time <= MAX_LATENCY_MS (both configurable via env).
"""

import csv
import glob
import os
import re
from collections import defaultdict

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.colors import LogNorm  # noqa: E402

RESULTS = os.getenv("RESULTS_DIR", "results")
MAX_FAIL = float(os.getenv("MAX_FAIL", "0.01"))            # 1 % failures
# 4 s is the user-facing budget used to define "max sustainable users". The old note here
# justified it with "a cold n=3 request costs ~5.4 s", which contradicted itself: a budget
# below the cost of one cold request would be unmeetable. Two things changed it. The figure
# was measured while the intra-op thread count was silently reset (see _pin_threads in
# app/services/detector.py), and imgsz is now 448, so 6 images cost ~2.3 s, not 5.4 s. The
# budget is therefore ~1.7x a cold n=3 request, and cache hits return in milliseconds.
# Override with MAX_LATENCY_MS.
MAX_LATENCY_MS = float(os.getenv("MAX_LATENCY_MS", "4000"))
# The first step of a run starts on cold caches: every car park has to be detected once before
# the 60 s cache can serve it, so that step measures warm-up, not the load level. With
# DROP_FIRST_STEP=1 it is left out of the table and the plots.
DROP_FIRST_STEP = os.getenv("DROP_FIRST_STEP", "0") == "1"


def _f(v):
    """Locust CSVs contain "N/A" and empty cells; return None for anything unparseable."""
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


SKIPPED: list[str] = []
WARMUP: list[str] = []
MAX_WINDOW_SECONDS = 600            # a step is 40 to 120 s; anything near this is a seam, not a step


def log_skip(path, users, reqs, span):
    SKIPPED.append(f"{os.path.basename(path)}: {users} users dropped (requests={reqs}, span={span:.0f}s)")


def failure_breakdown(pods):
    """Split Locust failures into load shedding, other HTTP errors, and no response.

    503 is the service refusing work on purpose and belongs in the capacity story. Any other
    status (502, 504, 500) is an error the service itself returned. "HTTP 0", connection resets
    and OSError are the client or the network path failing to reach the service at all, and
    counting them as either would credit the service with a response it never sent.
    """
    path = os.path.join(RESULTS, f"pods_{pods}_failures.csv")
    shed = http = other = 0
    if os.path.exists(path):
        with open(path) as fh:
            for row in csv.DictReader(fh):
                n = int(row.get("Occurrences") or 0)
                m = re.search(r"HTTP (\d+)", row.get("Error") or "")
                if m and m.group(1) == "503":
                    shed += n
                elif m and m.group(1) != "0":
                    http += n
                else:
                    other += n
    return shed, http, other


def load(path):
    """Aggregate the 'Aggregated' rows of a stats-history file per user-count step."""
    with open(path) as fh:
        rows_all = [r for r in csv.DictReader(fh) if r["Name"] == "Aggregated"]
    # Locust APPENDS to an existing _stats_history.csv, so a re-run leaves both runs in one
    # file. Their cumulative counters restart, which shows up as a step whose request count is
    # lower than the previous row's; differencing across that seam produces negative rates and
    # phantom failures. Keep only the rows after the last restart.
    start = 0
    for i in range(1, len(rows_all)):
        if int(rows_all[i]["Total Request Count"]) < int(rows_all[i - 1]["Total Request Count"]):
            start = i
    rows_all = rows_all[start:]
    per_users = defaultdict(list)
    for row in rows_all:
        per_users[int(row["User Count"])].append(row)
    steps = []
    for users, rows in sorted(per_users.items()):
        if users == 0:
            continue                                       # Locust logs a user_count=0 row at startup
        rows = rows[len(rows) // 3:]                       # drop the ramp-in third of each step
        if not rows:
            continue
        # Locust's per-row Total counts are cumulative → use the first/last row of the step.
        first, last = rows[0], rows[-1]
        reqs = int(last["Total Request Count"]) - int(first["Total Request Count"])
        fails = int(last["Total Failure Count"]) - int(first["Total Failure Count"])
        # "Total Average Response Time" is cumulative from the start of the run, not the
        # average for this step. Averaging that column mixes in every earlier user level,
        # the ramp and the cold cache: at 1 pod and 6 users it reported 618.8 ms where the
        # step itself averaged 87.2 ms. Recover the step average by differencing the
        # cumulative totals, avg x count, across the window.
        a0, a1 = _f(first.get("Total Average Response Time")), _f(last.get("Total Average Response Time"))
        n0 = int(first["Total Request Count"])
        avg = a1 or 0.0
        if a0 is not None and a1 is not None and reqs > 0:
            avg = (a1 * (n0 + reqs) - a0 * n0) / reqs
        # Averaging per-row 95th percentiles is not the 95th percentile of the window, and
        # the raw latencies needed to compute one are not in this file. Report the worst
        # per-row value instead and name it for what it is.
        p95s = [v for v in (_f(r.get("95%")) for r in rows) if v is not None]
        p95 = max(p95s) if p95s else 0.0
        # Throughput from the same window as everything else: completed requests over
        # elapsed time, rather than the mean of Locust's rolling rate.
        t0, t1 = _f(first.get("Timestamp")), _f(last.get("Timestamp"))
        span = (t1 - t0) if (t0 and t1 and t1 > t0) else 0.0
        # A window is only usable if it is one contiguous stretch of one run. Negative or zero
        # request counts, time running backwards, and gaps far longer than a step all mean the
        # rows were not produced by a single uninterrupted measurement. Such a window is
        # dropped, not clamped: clamping a negative rate to zero hides the fact that the file
        # is not what it claims to be.
        if reqs <= 0 or fails < 0 or span <= 0 or span > MAX_WINDOW_SECONDS:
            log_skip(path, users, reqs, span)
            continue
        rps = reqs / span
        fail_ratio = fails / reqs
        steps.append({"users": users, "avg_ms": avg, "p95_ms": p95, "rps": rps,
                      # Load shedding returns 503 in milliseconds, which inflates raw req/s.
                      # Goodput counts only successful requests over the same window.
                      "goodput": (reqs - fails) / span,
                      "fail_ratio": fail_ratio, "requests": reqs, "failures": fails})
    if DROP_FIRST_STEP and steps:
        WARMUP.append(f"{os.path.basename(path)}: {steps[0]['users']} users")
        steps = steps[1:]
    return steps


def main():
    series = {}
    for path in sorted(glob.glob(os.path.join(RESULTS, "pods_*_stats_history.csv"))):
        pods = int(re.search(r"pods_(\d+)_", path).group(1))
        series[pods] = load(path)
    if not series:
        raise SystemExit(f"no results/pods_N_stats_history.csv files in {RESULTS}/")

    rows = []
    for pods, steps in sorted(series.items()):
        ok = [s for s in steps if s["fail_ratio"] <= MAX_FAIL and s["avg_ms"] <= MAX_LATENCY_MS]
        best = max(ok, key=lambda s: s["users"]) if ok else steps[0]
        peak = max(steps, key=lambda s: s["goodput"])       # best goodput at any load
        # Every number in a row must come from the same step, or the row describes a point the
        # run never visited: goodput taken from the best step while latency comes from the top
        # step reads as though one load produced both. The peak is reported separately, with
        # the load it happened at.
        rows.append((pods, best["users"] if ok else 0, best["avg_ms"], best["p95_ms"],
                     best["goodput"], best["fail_ratio"], best["rps"],
                     peak["goodput"], peak["users"]))

    # 1-pod goodput at its own SLO step. A folder without a 1-pod run has no baseline, and
    # dividing by its own smallest configuration would print a ratio that means nothing.
    base_goodput = rows[0][4] if rows and rows[0][0] == 1 and rows[0][4] else None
    with open(os.path.join(RESULTS, "results_table.md"), "w") as fh:
        # "Users sustained", not "maximum users": if no configuration fails at the top of
        # the ramp the experiment has found a floor, not a ceiling. "Worst p95 in window"
        # because averaging per-row percentiles does not give the window's percentile.
        fh.write("| Pods | Highest step meeting SLO (fail≤%.0f%%, avg≤%.0f s) | Avg latency there (ms) | Worst sampled p95 there (ms) | Goodput there (req/s) | Failure rate there | Peak goodput (req/s @ users) | 503 shed (run) | Other HTTP errors (run) | No response (run) | Goodput per pod vs 1 pod |\n"
                 % (MAX_FAIL * 100, MAX_LATENCY_MS / 1000))
        fh.write("|---|---|---|---|---|---|---|---|---|---|---|\n")
        for pods, users, avg, p95, gp, fr, _raw, peak_gp, peak_users in rows:
            # Goodput per pod, relative to one pod: (gp / gp_1) / pods. It is a per-replica
            # efficiency, not a throughput ratio, and it is only comparable across rows that
            # reached the same load.
            eff = f"{(gp / base_goodput) / pods * 100:.0f}%" if base_goodput else "n/a (no 1-pod run here)"
            shed, http, other = failure_breakdown(pods)
            users_cell = str(users) if users else "none"
            fh.write(f"| {pods} | {users_cell} | {avg:.0f} | {p95:.0f} | {gp:.2f} | {fr*100:.1f}% | "
                     f"{peak_gp:.2f} @ {peak_users} | {shed} | {http} | {other} | {eff} |\n")
        fh.write("\nEvery number left of \"Peak goodput\" comes from the same load step. The three\n"
                 "failure counts are totals for the whole run. \"Worst sampled p95\" is the largest\n"
                 "per-row 95th percentile inside that step, not the percentile of its raw samples.\n")
        if SKIPPED:
            fh.write("\nWindows dropped as not part of one contiguous run:\n")
            for line in SKIPPED:
                fh.write(f"- {line}\n")
        if WARMUP:
            fh.write("\nFirst step of each run left out, because it starts on cold caches:\n")
            for line in WARMUP:
                fh.write(f"- {line}\n")
    with open(os.path.join(RESULTS, "results_table.md")) as fh:
        print(fh.read())

    # Plot 1: latency vs users
    fig, ax = plt.subplots(figsize=(8, 5))
    for pods, steps in sorted(series.items()):
        ax.plot([s["users"] for s in steps], [s["avg_ms"] for s in steps], marker="o", label=f"{pods} pod(s)")
    ax.axhline(MAX_LATENCY_MS, ls="--", color="grey", lw=1, label="latency SLO")
    ax.set_xlabel("Concurrent Locust users"); ax.set_ylabel("Average response time (ms)")
    ax.set_title("Average latency vs concurrent users per replica count"); ax.grid(alpha=0.3); ax.legend()
    fig.tight_layout(); fig.savefig(os.path.join(RESULTS, "plot_latency_vs_users.png"), dpi=150)

    # Plot 1b: the same averages as a grid. The line chart answers "how does one configuration
    # behave as load grows"; the grid answers "at this load, which configuration is fastest",
    # which is the comparison the results table is making and the lines cross too often to show.
    fig, ax = plt.subplots(figsize=(8, 4.5))
    pod_counts = sorted(series)
    user_levels = sorted({s["users"] for steps in series.values() for s in steps})
    grid = [[next((s["avg_ms"] for s in series[p] if s["users"] == u), float("nan"))
             for u in user_levels] for p in pod_counts]
    # Log colour scale: latency spans 66 ms to 3850 ms, and on a linear scale the single
    # saturated cell flattens everything else into one shade of green, hiding the structure
    # the grid exists to show.
    finite = [v for row in grid for v in row if v == v]
    im = ax.imshow(grid, aspect="auto", cmap="RdYlGn_r", origin="lower",
                   norm=LogNorm(vmin=min(finite), vmax=max(finite)))
    ax.set_xticks(range(len(user_levels)), [str(u) for u in user_levels])
    ax.set_yticks(range(len(pod_counts)), [f"{p} pod(s)" for p in pod_counts])
    for i, row in enumerate(grid):
        for j, v in enumerate(row):
            if v == v:                                     # skip NaN
                ax.text(j, i, f"{v:.0f}", ha="center", va="center", fontsize=8)
    ax.set_xlabel("Concurrent Locust users"); ax.set_title("Average response time (ms) by replica count and load")
    fig.colorbar(im, ax=ax, label="Average response time (ms)")
    fig.tight_layout(); fig.savefig(os.path.join(RESULTS, "plot_latency_grid.png"), dpi=150)

    # Plot 1c: the tail of the same distribution. The average hides where a configuration starts
    # to hurt: at 8 pods the mean is still 441 ms at 330 users while the worst sampled 95th
    # percentile is already 1700.
    fig, ax = plt.subplots(figsize=(8, 5))
    for pods, steps in sorted(series.items()):
        ax.plot([s["users"] for s in steps], [s["p95_ms"] for s in steps], marker="s", label=f"{pods} pod(s)")
    ax.axhline(MAX_LATENCY_MS, ls="--", color="grey", lw=1, label="latency SLO")
    ax.set_xlabel("Concurrent Locust users"); ax.set_ylabel("Worst sampled p95 (ms)")
    ax.set_title("Tail latency vs concurrent users per replica count"); ax.grid(alpha=0.3); ax.legend()
    fig.tight_layout(); fig.savefig(os.path.join(RESULTS, "plot_p95_vs_users.png"), dpi=150)

    # Plot 2: throughput vs users
    fig, ax = plt.subplots(figsize=(8, 5))
    for pods, steps in sorted(series.items()):
        ax.plot([s["users"] for s in steps], [s["goodput"] for s in steps], marker="o", label=f"{pods} pod(s)")
    ax.set_xlabel("Concurrent Locust users"); ax.set_ylabel("Goodput (successful requests/s)")
    ax.set_title("Goodput vs concurrent users per replica count\n(503-shed requests excluded)")
    ax.grid(alpha=0.3); ax.legend()
    fig.tight_layout(); fig.savefig(os.path.join(RESULTS, "plot_throughput_vs_users.png"), dpi=150)

    # Plot 3: scaling efficiency
    fig, ax1 = plt.subplots(figsize=(7, 4.5))
    pods = [r[0] for r in rows]
    ax1.bar(pods, [r[1] for r in rows], color="tab:blue", alpha=0.7, label="max users at SLO")
    ax1.set_xlabel("Pods"); ax1.set_ylabel("Max sustainable users"); ax1.set_xticks(pods)
    ax2 = ax1.twinx(); ax2.plot(pods, [r[4] for r in rows], marker="s", color="tab:red", label="peak goodput")
    if base_goodput:
        ax2.plot(pods, [base_goodput * p for p in pods], ls="--", color="grey", label="ideal linear")
    ax2.set_ylabel("Goodput (req/s)")
    ax1.set_title("Horizontal scaling: capacity vs replica count")
    h1, l1 = ax1.get_legend_handles_labels(); h2, l2 = ax2.get_legend_handles_labels(); ax1.legend(h1 + h2, l1 + l2, loc="upper left")
    fig.tight_layout(); fig.savefig(os.path.join(RESULTS, "plot_scaling.png"), dpi=150)
    print("plots written to", RESULTS)


if __name__ == "__main__":
    main()
