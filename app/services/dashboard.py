"""Operational dashboard rendered with matplotlib (Agg backend).

The PNG is produced on demand in a worker thread (matplotlib is CPU work and
not async-friendly), guarded by a lock because pyplot is not thread-safe, and
cached for a couple of seconds so a busy dashboard can't DoS the pod.
"""

import asyncio
import io
import threading
import time

import matplotlib

matplotlib.use("Agg")
from datetime import datetime  # noqa: E402

import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.dates import DateFormatter  # noqa: E402

from app.services.registry import CarParkRegistry  # noqa: E402
from app.services.request_log import RequestLog  # noqa: E402

_lock = threading.Lock()


class DashboardRenderer:
    def __init__(self, registry: CarParkRegistry, request_log: RequestLog, window_seconds: int = 300,
                 active_window_seconds: int = 30, cache_seconds: float = 2.0):
        self.registry = registry
        self.request_log = request_log
        self.window = window_seconds
        self.active_window = active_window_seconds
        self.cache_seconds = cache_seconds
        self._cached: tuple[float, bytes] | None = None

    async def render_png(self) -> bytes:
        now = time.monotonic()
        if self._cached and now - self._cached[0] < self.cache_seconds:
            return self._cached[1]
        png = await asyncio.to_thread(self._render)
        self._cached = (time.monotonic(), png)
        return png

    def _render(self) -> bytes:
        ts = self.request_log.timeseries(self.window, bucket_seconds=5)
        buckets = ts["buckets"]
        x = [datetime.fromtimestamp(b["t"]) for b in buckets]
        active_users, active_reqs = self.request_log.active_users(self.active_window)
        snapshot = self.registry.snapshot()
        scanned = [(cp, st) for cp, st in snapshot if st is not None]
        scanned.sort(key=lambda t: -t[1].available_spaces)
        total_available = sum(st.available_spaces for _, st in scanned)

        with _lock:
            fig, axes = plt.subplots(2, 2, figsize=(13, 7.5))
            fig.suptitle(
                f"SmartPark operations – {datetime.now():%Y-%m-%d %H:%M:%S}   |   "
                f"active users (last {self.active_window}s): {active_users}   |   "
                f"requests (last {self.active_window}s): {active_reqs}   |   "
                f"car parks: {len(snapshot)} (scanned {len(scanned)}, {total_available} spaces free)",
                fontsize=11,
            )
            ax = axes[0][0]
            ax.plot(x, [b["rps"] for b in buckets], color="tab:blue", label="requests/s")
            ax.plot(x, [b["errors"] / ts["bucket_seconds"] for b in buckets], color="tab:red", label="5xx/s")
            ax.set_title(f"Core API throughput (last {self.window // 60} min)")
            ax.legend(loc="upper left"); ax.grid(alpha=0.3)

            ax = axes[0][1]
            ax.plot(x, [b["p50"] for b in buckets], color="tab:green", label="p50")
            ax.plot(x, [b["p95"] for b in buckets], color="tab:orange", label="p95")
            ax.set_title("Latency (ms)"); ax.legend(loc="upper left"); ax.grid(alpha=0.3)

            ax = axes[1][0]
            ax.bar(x, [b["users"] for b in buckets], width=5 / 86400, color="tab:purple")
            ax.set_title("Distinct users per 5 s bucket"); ax.grid(alpha=0.3)

            ax = axes[1][1]
            top = scanned[:20]
            if top:
                ax.barh([cp.carpark_id for cp, _ in top][::-1], [st.available_spaces for _, st in top][::-1],
                        color="tab:cyan")
            ax.set_title("Available spaces – last known (top 20 car parks)")
            ax.grid(alpha=0.3, axis="x")

            for ax in (axes[0][0], axes[0][1], axes[1][0]):
                ax.xaxis.set_major_formatter(DateFormatter("%H:%M:%S"))
                ax.tick_params(axis="x", labelrotation=30, labelsize=8)
            fig.tight_layout(rect=(0, 0, 1, 0.95))
            buf = io.BytesIO()
            fig.savefig(buf, format="png", dpi=100)
            plt.close(fig)
        return buf.getvalue()


DASHBOARD_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>SmartPark operations</title>
<meta http-equiv="refresh" content="5">
<style>body{font-family:system-ui,sans-serif;margin:16px;background:#fafafa;color:#222}
img{max-width:100%;border:1px solid #ddd;background:#fff}
pre{background:#fff;border:1px solid #ddd;padding:8px;overflow:auto;font-size:12px}
a{margin-right:12px}</style></head>
<body>
<h2>SmartPark – operational dashboard <small style="font-weight:normal">(pod: {hostname}, auto-refresh 5 s)</small></h2>
<p><a href="/api/ops/carparks">car parks</a> <a href="/api/ops/active-users">active users</a>
<a href="/api/ops/requests">request log</a> <a href="/api/ops/stats">pod stats</a> <a href="/docs">OpenAPI</a></p>
<img src="/api/ops/dashboard.png?ts={ts}" alt="dashboard">
<h3>Pod stats</h3><pre>{stats}</pre>
</body></html>"""
