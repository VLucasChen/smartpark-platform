"""Car park registry.

The platform "discovers" car parks at startup: we generate ``num_carparks``
deterministic entries (ids ``CBD_001``…) each with a camera URL.  The registry
also keeps the last known detection per car park so the operator API
(`/api/ops/carparks`) can show current availability without re-running the model.

In a production system this table would live in a database / config service;
for this project an in-memory table seeded from configuration is sufficient
and is enough here: how the platform discovers car parks is a design choice.
"""

import random
import threading
from dataclasses import dataclass
from datetime import UTC, datetime

_STREETS = [
    "Collins", "Bourke", "Flinders", "Elizabeth", "Swanston", "Lonsdale", "La Trobe",
    "Exhibition", "Russell", "Spring", "William", "Queen", "King", "Spencer",
    "Little Collins", "Little Bourke", "Flinders Lane", "Docklands", "Southbank", "Federation",
]
_SUFFIXES = ["Street East", "Street West", "Central", "Plaza", "Tower", "Square"]


@dataclass(frozen=True)
class CarPark:
    carpark_id: str
    name: str
    camera_url: str


@dataclass
class CarParkStatus:
    available_spaces: int
    occupied_spaces: int
    confidence_score: float
    updated_at: datetime


class CarParkRegistry:
    def __init__(self, num_carparks: int, camera_base_url: str):
        self._carparks: dict[str, CarPark] = {}
        self._status: dict[str, CarParkStatus] = {}
        self._lock = threading.Lock()
        for i in range(num_carparks):
            cid = f"CBD_{i + 1:03d}"
            name = f"{_STREETS[i % len(_STREETS)]} {_SUFFIXES[(i // len(_STREETS)) % len(_SUFFIXES)]}"
            self._carparks[cid] = CarPark(
                carpark_id=cid,
                name=name,
                camera_url=f"{camera_base_url.rstrip('/')}/api/takephoto?carpark_id={cid}",
            )

    # --- lookup ---
    def __len__(self) -> int:
        return len(self._carparks)

    def __contains__(self, carpark_id: str) -> bool:
        return carpark_id in self._carparks

    def get(self, carpark_id: str) -> CarPark | None:
        return self._carparks.get(carpark_id)

    def all(self) -> list[CarPark]:
        return list(self._carparks.values())

    def sample(self, k: int) -> list[CarPark]:
        """k random car parks (k is clamped to the registry size)."""
        return random.sample(self.all(), min(k, len(self._carparks)))

    # --- last known status (served by /api/ops/carparks) ---
    def update_status(self, carpark_id: str, available: int, occupied: int, confidence: float) -> None:
        with self._lock:
            self._status[carpark_id] = CarParkStatus(available, occupied, confidence, datetime.now(UTC))

    def status(self, carpark_id: str) -> CarParkStatus | None:
        return self._status.get(carpark_id)

    def snapshot(self) -> list[tuple[CarPark, CarParkStatus | None]]:
        with self._lock:
            return [(cp, self._status.get(cid)) for cid, cp in self._carparks.items()]
