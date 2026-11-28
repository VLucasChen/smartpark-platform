"""In-memory request log and the queries built on it (the active-users count).

A bounded ``deque`` keeps the newest ``maxlen`` requests; older ones fall off
automatically so memory is constant.  Note this is per pod – with N replicas
each pod sees roughly 1/N of the traffic (see README "Known limitations").
"""

import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from itertools import islice


@dataclass(frozen=True)
class RequestRecord:
    ts: float            # epoch seconds
    path: str
    uuid: str | None
    status: int
    latency_ms: float


class RequestLog:
    CORE_PATHS = ("/api/find-carparks", "/api/annotate-carpark")

    def __init__(self, maxlen: int = 20000):
        self._records: deque[RequestRecord] = deque(maxlen=maxlen)
        self._lock = threading.Lock()

    def record(self, path: str, user_uuid: str | None, status: int, latency_ms: float) -> None:
        with self._lock:
            self._records.append(RequestRecord(time.time(), path, user_uuid, status, latency_ms))

    def _since(self, seconds: float, core_only: bool = True) -> list[RequestRecord]:
        cutoff = time.time() - seconds
        with self._lock:
            # deque is time-ordered; walk from the newest end until we pass the cutoff.
            out = []
            for rec in reversed(self._records):
                if rec.ts < cutoff:
                    break
                if not core_only or rec.path in self.CORE_PATHS:
                    out.append(rec)
        return out

    def active_users(self, window_seconds: int) -> tuple[int, int]:
        """(distinct uuids, requests) that hit the core API in the last window."""
        recs = self._since(window_seconds)
        return len({r.uuid for r in recs if r.uuid}), len(recs)

    def active_uuids(self, window_seconds: int) -> tuple[set[str], int]:
        """The uuids themselves, so several pods' answers can be merged without double count.

        the active-users count asks for the users of the *platform*, and this log lives in one pod's memory.
        Counts cannot be added up: the same user reaching two pods would be counted twice.
        The sets can be merged, so the fan-out in the router exchanges these instead.
        """
        recs = self._since(window_seconds)
        return {r.uuid for r in recs if r.uuid}, len(recs)

    def recent(self, limit: int = 100) -> list[dict]:
        with self._lock:
            # islice over the deque instead of copying all 20 000 records to keep five.
            recs = list(islice(self._records, max(0, len(self._records) - limit), None))
        return [{**asdict(r), "time": datetime.fromtimestamp(r.ts, tz=UTC).isoformat(timespec="milliseconds")}
                for r in reversed(recs)]

    def timeseries(self, window_seconds: int, bucket_seconds: int = 5) -> dict:
        """Per-bucket request count, error count, p50/p95 latency and active users."""
        recs = self._since(window_seconds)
        now = time.time()
        n_buckets = max(1, window_seconds // bucket_seconds)
        start = now - n_buckets * bucket_seconds
        buckets = [{"t": start + i * bucket_seconds, "count": 0, "errors": 0, "lat": [], "users": set()}
                   for i in range(n_buckets)]
        for r in recs:
            i = int((r.ts - start) // bucket_seconds)
            if 0 <= i < n_buckets:
                b = buckets[i]
                b["count"] += 1
                b["errors"] += r.status >= 500
                b["lat"].append(r.latency_ms)
                if r.uuid:
                    b["users"].add(r.uuid)
        for b in buckets:
            lat = sorted(b["lat"])
            b["p50"] = lat[len(lat) // 2] if lat else 0.0
            b["p95"] = lat[int(len(lat) * 0.95)] if lat else 0.0
            b["rps"] = b["count"] / bucket_seconds
            b["users"] = len(b["users"])
            del b["lat"]
        return {"bucket_seconds": bucket_seconds, "buckets": buckets}
