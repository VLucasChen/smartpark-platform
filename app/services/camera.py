"""Camera simulation.

Each car park "camera" is modelled by ``GET /api/takephoto?carpark_id=…`` which
returns a random image from the provided dataset.  ``CameraService`` has two
halves:

* ``capture()``     – the camera side: pick a random file and return its bytes.
* ``take_photo()``  – the platform side: fetch the photo from the car park's
  camera URL over HTTP (``camera_mode=http``, the default and what a real
  deployment does) or short-circuit to ``capture()`` in-process (``camera_mode=local``,
  handy for tests / single-process experiments).
"""

import asyncio
import base64
import binascii
import logging
import os
import random
from dataclasses import dataclass
from datetime import UTC, datetime

import httpx

from app.services.registry import CarPark

log = logging.getLogger("smartpark.camera")
_IMAGE_EXTS = (".jpg", ".jpeg", ".png")


class CameraError(Exception):
    pass


@dataclass(frozen=True)
class Photo:
    carpark_id: str
    filename: str
    captured_at: str
    data: bytes


class CameraService:
    def __init__(self, images_dir: str, mode: str = "http", timeout_seconds: float = 5.0):
        self.images_dir = images_dir
        self.mode = mode
        # Skip dotfiles: macOS tar writes AppleDouble sidecars ("._img001.jpg") that
        # carry xattrs, not pixels, and PIL raises UnidentifiedImageError on them.
        self._files = sorted(
            f for f in os.listdir(images_dir)
            if f.lower().endswith(_IMAGE_EXTS) and not f.startswith(".")
        ) if os.path.isdir(images_dir) else []
        if not self._files:
            raise RuntimeError(f"No images found in {images_dir!r} – check SMARTPARK_IMAGES_DIR")
        self._client = httpx.AsyncClient(
            timeout=timeout_seconds,
            limits=httpx.Limits(max_connections=200, max_keepalive_connections=50),
        )
        log.info("camera ready", extra={"data": {"images": len(self._files), "mode": mode}})

    @property
    def image_count(self) -> int:
        return len(self._files)

    async def aclose(self) -> None:
        await self._client.aclose()

    # --- camera side ---
    async def capture(self, carpark_id: str) -> Photo:
        filename = random.choice(self._files)
        path = os.path.join(self.images_dir, filename)
        data = await asyncio.to_thread(_read_file, path)   # disk IO off the event loop
        return Photo(carpark_id, filename, datetime.now(UTC).isoformat(timespec="seconds"), data)

    # --- platform side ---
    async def take_photo(self, carpark: CarPark) -> Photo:
        if self.mode == "local":
            return await self.capture(carpark.carpark_id)
        try:
            resp = await self._client.get(carpark.camera_url)
            resp.raise_for_status()
            body = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise CameraError(f"camera {carpark.carpark_id} unreachable: {exc}") from exc
        if body.get("status") != "success" or not body.get("image_base64"):
            raise CameraError(f"camera {carpark.carpark_id} returned error: {body.get('msg')}")
        try:
            data = base64.b64decode(body["image_base64"], validate=True)
        except (binascii.Error, ValueError) as exc:
            # A truncated or corrupt payload is a camera fault like any other. Letting the
            # raw ValueError escape made annotate() answer 500 while the identical failure
            # on the find-carparks path was already counted as a camera error.
            raise CameraError(f"camera {carpark.carpark_id} sent undecodable image data") from exc
        return Photo(
            carpark_id=carpark.carpark_id,
            filename=body.get("image_filename", ""),
            captured_at=body.get("captured_at", ""),
            data=data,
        )


def _read_file(path: str) -> bytes:
    with open(path, "rb") as fh:
        return fh.read()
