"""Tiny thread-safe TTL cache (per pod).

Kept deliberately simple: a dict of ``key -> (expires_at, value)``.  Expired
entries are dropped lazily on read and swept when the cache grows past
``max_entries``.  Statistics are exposed for the ops endpoints so cache
effectiveness can be discussed with real numbers.
"""

import threading
import time
from collections.abc import Hashable
from typing import Any


class TTLCache:
    def __init__(self, ttl_seconds: float, max_entries: int = 10_000):
        self.ttl = ttl_seconds
        self.max_entries = max_entries
        self._data: dict[Hashable, tuple[float, Any]] = {}
        self._lock = threading.Lock()
        self.hits = 0
        self.misses = 0

    def get(self, key: Hashable) -> Any | None:
        now = time.monotonic()
        with self._lock:
            item = self._data.get(key)
            if item is None or item[0] <= now:
                if item is not None:
                    del self._data[key]
                self.misses += 1
                return None
            self.hits += 1
            return item[1]

    def set(self, key: Hashable, value: Any, ttl: float | None = None) -> None:
        """Store ``value`` for ``ttl`` seconds, or for the cache's own TTL when not given (a count
        read from the shared cache is kept only for what is left of its shared lifetime)."""
        now = time.monotonic()
        with self._lock:
            if len(self._data) >= self.max_entries:
                self._data = {k: v for k, v in self._data.items() if v[0] > now}
                # Sweeping only removes *expired* entries. If everything is still live the
                # cache would keep growing past the limit it advertises, so drop the oldest
                # entries by expiry until it fits. Unreachable at this project's scale, but
                # a bound that is not enforced is not a bound.
                while len(self._data) >= self.max_entries:
                    self._data.pop(min(self._data, key=lambda k: self._data[k][0]))
            self._data[key] = (now + (self.ttl if ttl is None else min(ttl, self.ttl)), value)

    def discard(self, key: Hashable) -> None:
        with self._lock:
            self._data.pop(key, None)

    def __len__(self) -> int:
        return len(self._data)

    def stats(self) -> dict[str, float | int]:
        total = self.hits + self.misses
        return {"entries": len(self._data), "hits": self.hits, "misses": self.misses,
                "hit_rate": round(self.hits / total, 3) if total else 0.0, "ttl_seconds": self.ttl}
