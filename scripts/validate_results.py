#!/usr/bin/env python3
"""Gate the benchmark output before it is reported.

Every conclusion this project got wrong came from data that looked reasonable: two runs merged
into one CSV, the load balancer's warm-up charged to the service, a load generator measured
instead of the service. Each of those leaves a signature in the files. This script looks for
the signatures and refuses the data if it finds one, so "the numbers are fine" stops being a
judgement and becomes a check that either passes or does not.

Usage: python scripts/validate_results.py [prefix]      (prefix: "pods" or "sat_pods")
"""
import csv
import datetime
import glob
import os
import re
import sys

RESULTS = os.getenv("RESULTS_DIR", os.path.join(os.path.dirname(__file__), "..", "results"))
STEP_SECONDS = float(os.getenv("STEP_SECONDS", "40"))
THINK_MEAN = (float(os.getenv("THINK_MIN", "1")) + float(os.getenv("THINK_MAX", "3"))) / 2


def failure_kind(error):
    """'shed' for 503, 'http' for any other status the service sent, 'transport' for no response."""
    m = re.search(r"HTTP (\d+)", error)
    if m and m.group(1) == "503":
        return "shed"
    if m and m.group(1) != "0":
        return "http"
    return "transport"


def rows_of(path):
    with open(path) as fh:
        return [r for r in csv.DictReader(fh) if r["Name"] == "Aggregated"]


def check(path):
    """Return (list of failures, list of notes) for one configuration's history file."""
    bad, notes = [], []
    rows = rows_of(path)
    if not rows:
        return [f"{os.path.basename(path)}: no Aggregated rows"], notes

    # 1. One run per file. Locust appends, so a re-run leaves both runs in one file and the
    #    cumulative counters restart. Differencing across that seam invents negative rates.
    for i in range(1, len(rows)):
        if int(rows[i]["Total Request Count"]) < int(rows[i - 1]["Total Request Count"]):
            bad.append(f"counter restart at row {i} ({rows[i - 1]['Total Request Count']} -> "
                       f"{rows[i]['Total Request Count']}): the file holds more than one run")

    # 2. Time moves forward, in steps, with no long gap. A gap means the measurement stopped.
    ts = [float(r["Timestamp"]) for r in rows]
    for i in range(1, len(ts)):
        if ts[i] < ts[i - 1]:
            bad.append(f"time runs backwards at row {i}")
        if ts[i] - ts[i - 1] > 3 * STEP_SECONDS:
            bad.append(f"gap of {ts[i] - ts[i - 1]:.0f}s at row {i}: the run was interrupted")

    # 3. Failures must be the service answering, not the client or the network failing to reach
    #    it. 503 is load shedding. Any other status (502, 504, 500) is an HTTP response from the
    #    service: an error, but one it made. HTTP 0, resets and OSError mean no HTTP response was
    #    received at all; only those are transport failures.
    pods = re.search(r"_(\d+)_stats_history", path).group(1)
    fpath = os.path.join(os.path.dirname(path), os.path.basename(path).replace("_stats_history", "_failures"))
    shed = other = http_errors = 0
    first_transport_ts = None
    has_first_seen = False
    if os.path.exists(fpath):
        with open(fpath) as fh:
            reader = csv.DictReader(fh)
            has_first_seen = "First Seen" in (reader.fieldnames or [])
            for r in reader:
                n = int(r.get("Occurrences") or 0)
                kind = failure_kind(r.get("Error") or "")
                if kind == "shed":
                    shed += n
                    continue
                if kind == "http":
                    http_errors += n
                    continue
                other += n
                # "First Seen" is the only per-error-type timing Locust records, so the start of
                # the transport failures has to come from here. Reading the history's failure
                # column instead would date them from the first 503, which is a different event.
                seen = r.get("First Seen") or ""
                if seen and (first_transport_ts is None or seen < first_transport_ts):
                    first_transport_ts = seen
    #    A broken run and a tail at maximum load look different: a run whose load balancer was
    #    not ready, or that stalled, produces these errors in bulk and from early in the ramp.
    #    The rule is therefore proportional and positional, not "any occurrence": more than
    #    0.5% of requests, or any occurrence below the top third of the ramp, fails the run.
    total = int(rows[-1]["Total Request Count"]) or 1
    peak_users = max(int(r["User Count"] or 0) for r in rows)
    first_bad = None
    if first_transport_ts:
        stamp = datetime.datetime.strptime(first_transport_ts, "%Y-%m-%dT%H:%M:%SZ").replace(
            tzinfo=datetime.UTC).timestamp()
        for r in rows:
            if float(r["Timestamp"]) >= stamp:
                first_bad = int(r["User Count"] or 0)
                break
    if other and (other / total > 0.005 or (first_bad or peak_users) < peak_users * 2 / 3):
        bad.append(f"{other} failures were not HTTP responses ({other / total * 100:.2f}% of "
                   f"requests, first at {first_bad} users): a run that fails this way is not "
                   f"measuring the service")
    elif other and not has_first_seen:
        # Newer Locust versions do not record when an error was first seen, so the positional
        # half of the rule cannot run. Say so instead of reporting a check that did not happen.
        notes.append(f"{pods} pod(s): WARNING - {other} transport-layer failures "
                     f"({other / total * 100:.2f}%), under the 0.5% limit; where in the ramp they "
                     f"started is not recorded by this Locust version, so only the share was checked.")
    elif other:
        notes.append(f"{pods} pod(s): WARNING - {other} transport-layer failures "
                     f"({other / total * 100:.2f}%), confined to the top of the ramp (from "
                     f"{first_bad} users). Counted in the failure rate, excluded from shed.")
    notes.append(f"{pods} pod(s): {shed} shed (503), {http_errors} other HTTP errors from the service, "
                 f"{other} with no HTTP response")

    # 4. Was the service the limit, or the load generator? A closed-loop user issues at most
    #    1/(think + latency) requests per second, so the offered load has its own ceiling.
    #    A point whose goodput sits at that ceiling measured the harness, not the service.
    # The final row can carry a user count of zero, after the shape has stopped spawning; using
    # it would divide the offered load by nothing and report a ceiling of zero.
    last = next((r for r in reversed(rows) if int(r["User Count"] or 0) > 0), rows[-1])
    users = int(last["User Count"] or 0)
    avg_s = (float(last["Total Average Response Time"] or 0)) / 1000
    ceiling = users / (THINK_MEAN + avg_s) if users else 0
    gp = float(last["Requests/s"] or 0) - float(last["Failures/s"] or 0)
    #    This relation cannot tell the two apart on its own: a saturated service also satisfies
    #    it, because its own response time is what slows the users down. It flags a point as a
    #    lower bound; deciding whose limit it is needs evidence from outside this file.
    if ceiling and gp >= 0.9 * ceiling:
        notes.append(f"{pods} pod(s): LOWER BOUND - {gp:.0f} req/s at the offered-load relation's "
                     f"own limit ({ceiling:.0f} req/s); this point is not a measured capacity")
    else:
        notes.append(f"{pods} pod(s): below the offered-load limit - {gp:.0f} of {ceiling:.0f} req/s")
    return bad, notes


def main():
    prefix = sys.argv[1] if len(sys.argv) > 1 else "pods"
    paths = sorted(glob.glob(os.path.join(RESULTS, f"{prefix}_*_stats_history.csv")),
                   key=lambda p: int(re.search(r"_(\d+)_stats_history", p).group(1)))
    if not paths:
        raise SystemExit(f"no {prefix}_N_stats_history.csv in results/")

    # 5. The four points must be one experiment: same run, same order, no overlap.
    spans = []
    all_bad, all_notes = [], []
    for p in paths:
        bad, notes = check(p)
        all_bad += [f"{os.path.basename(p)}: {b}" for b in bad]
        all_notes += notes
        rows = rows_of(p)
        if rows:
            spans.append((os.path.basename(p), float(rows[0]["Timestamp"]), float(rows[-1]["Timestamp"])))
    for (n1, _, e1), (n2, s2, _) in zip(spans, spans[1:], strict=False):
        if s2 < e1:
            all_bad.append(f"{n1} and {n2} overlap in time: they were not run one after the other")

    print("── notes ──")
    for n in all_notes:
        print("  " + n)
    if spans:
        print(f"── span ── {len(spans)} points, "
              f"{(spans[-1][2] - spans[0][1]) / 60:.0f} min end to end")
    if all_bad:
        print("── FAILED ──")
        for b in all_bad:
            print("  " + b)
        raise SystemExit(1)
    print("── PASSED ── every check above is satisfied")


if __name__ == "__main__":
    main()
