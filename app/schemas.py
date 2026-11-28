"""Pydantic response models – the JSON contract of the API."""

from pydantic import BaseModel, Field


class CarParkResult(BaseModel):
    carpark_id: str
    name: str
    available_spaces: int
    occupied_spaces: int
    confidence_score: float


class FindCarparksResponse(BaseModel):
    uuid: str
    status: str = "success"
    msg: str = "success"
    speed_inference: str = Field(description='e.g. "812.4 ms" – total YOLO time for this request')
    requested_n: int
    returned_n: int
    queried_carparks: int
    cached: bool = False
    results: list[CarParkResult]


class AnnotateResponse(BaseModel):
    carpark_id: str
    status: str = "success"
    msg: str = "success"
    name: str | None = None
    available_spaces: int | None = None
    occupied_spaces: int | None = None
    speed_inference: str | None = None
    cached: bool = False
    image_base64: str | None = None


class TakePhotoResponse(BaseModel):
    carpark_id: str
    status: str = "success"
    msg: str = "success"
    image_filename: str | None = None
    captured_at: str | None = None
    image_base64: str | None = None


class ErrorResponse(BaseModel):
    status: str = "error"
    msg: str
    request_id: str | None = None


class CarParkStatus(BaseModel):
    carpark_id: str
    name: str
    available_spaces: int | None
    occupied_spaces: int | None
    confidence_score: float | None
    last_updated: str | None


class CarParkListResponse(BaseModel):
    count: int
    scanned: int
    total_available_spaces: int
    carparks: list[CarParkStatus]


class ActiveUsersResponse(BaseModel):
    window_seconds: int
    active_users: int                 # distinct uuids across every replica that answered
    requests_in_window: int           # this pod's own request count, not the platform's
    as_of: str
    pods_counted: int = 1             # replicas whose log contributed, including this one
    pods_unreachable: int = 0         # replicas that did not answer in time; the count is a floor
    # Only filled for scope=local, which is the call peers make: counts cannot be added up
    # without double counting a user who reached two pods, so the sets are exchanged instead.
    uuids: list[str] | None = None
