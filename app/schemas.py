"""Pydantic response models: the JSON contract of the API.

Every field carries a description and an example, because these models are what the API
reference renders. Counts come from a detector run on a camera frame, so they describe that
frame, not the live car park.
"""

from pydantic import BaseModel, ConfigDict, Field


class CarParkResult(BaseModel):
    carpark_id: str = Field(description="Stable id of the car park.", examples=["CBD_014"])
    name: str = Field(description="Display name.", examples=["Spencer Street East"])
    available_spaces: int = Field(description="Bays the detector labelled empty in the frame.", examples=[92])
    occupied_spaces: int = Field(description="Bays the detector labelled occupied in the frame.", examples=[8])
    confidence_score: float = Field(
        description="Mean detector confidence over every box in the frame, from 0 to 1.", examples=[0.93])


class FindCarparksResponse(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "uuid": "6f1c2e9a-6c0e-4c53-9d8a-2f7a8d1c0b11", "status": "success", "msg": "success",
        "speed_inference": "812.4 ms", "requested_n": 3, "returned_n": 3, "queried_carparks": 6, "cached": False,
        "results": [
            {"carpark_id": "CBD_014", "name": "Spencer Street East", "available_spaces": 92,
             "occupied_spaces": 8, "confidence_score": 0.93},
            {"carpark_id": "CBD_017", "name": "Flinders Lane East", "available_spaces": 36,
             "occupied_spaces": 4, "confidence_score": 0.92},
            {"carpark_id": "CBD_018", "name": "Docklands Street East", "available_spaces": 30,
             "occupied_spaces": 70, "confidence_score": 0.92}]}})

    uuid: str = Field(description="The caller id, echoed back unchanged.")
    status: str = Field("success", description="`success`, or `error` on the error responses.")
    msg: str = Field("success", description="`success`, or a note such as `n clamped from 20 to 10 by max_n`.")
    speed_inference: str = Field(
        description="Time the detector spent on the frames this request had to process. "
                    "`0.0 ms` when every count came from the cache.", examples=["812.4 ms"])
    requested_n: int = Field(description="The `n` the caller asked for, before any clamping.")
    returned_n: int = Field(description="How many car parks came back. Can be fewer than `n` if cameras failed.")
    queried_carparks: int = Field(description="How many car parks were sampled to pick the best `n` (2n).")
    cached: bool = Field(False, description="True when the whole answer came from the per-user cache (5 s).")
    results: list[CarParkResult] = Field(description="The car parks with the most free spaces, best first.")


class AnnotateResponse(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "carpark_id": "CBD_006", "status": "success", "msg": "success", "name": "Lonsdale Street East",
        "available_spaces": 47, "occupied_spaces": 53, "speed_inference": "239.3 ms", "cached": False,
        "image_base64": "/9j/4AAQSkZJRgABAQ..."}})

    carpark_id: str = Field(description="Id of the car park.", examples=["CBD_006"])
    status: str = Field("success", description="`success`, or `error`.")
    msg: str = Field("success", description="`success` or `served from cache`.")
    name: str | None = Field(None, description="Display name.")
    available_spaces: int | None = Field(None, description="Bays labelled empty in the returned frame.")
    occupied_spaces: int | None = Field(None, description="Bays labelled occupied in the returned frame.")
    speed_inference: str | None = Field(None, description="Detector time for this frame.", examples=["239.3 ms"])
    cached: bool = Field(False, description="True when this annotated frame came from the cache.")
    image_base64: str | None = Field(
        None, description="The frame with each bay boxed and labelled, as a base64-encoded JPEG. "
                          "It is the frame behind the car park's current count, so the image and the "
                          "ranking from `find-carparks` describe the same moment.")


class TakePhotoResponse(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "carpark_id": "CBD_006", "status": "success", "msg": "success", "image_filename": "img412.jpg",
        "captured_at": "2026-11-30T06:12:44+00:00", "image_base64": "/9j/4AAQSkZJRgABAQ..."}})

    carpark_id: str = Field(description="Id of the car park.", examples=["CBD_006"])
    status: str = Field("success", description="`success`, or `error`.")
    msg: str = Field("success", description="`success`, or a reason.")
    image_filename: str | None = Field(None, description="Which stored frame was served.")
    captured_at: str | None = Field(None, description="When the simulated camera took the photo (ISO 8601).")
    image_base64: str | None = Field(None, description="The raw frame, as a base64-encoded JPEG.")


class ErrorResponse(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "status": "error", "msg": "unknown carpark_id 'NOPE_999'", "request_id": "3108f2f98b6846a4"}})

    status: str = Field("error", description="Always `error`.")
    msg: str = Field(description="What went wrong, in a sentence.")
    request_id: str | None = Field(
        None, description="Id of the request, also sent as the `x-request-id` header and written to the "
                          "server log, so one failing call can be found.")


class CarParkStatus(BaseModel):
    carpark_id: str = Field(description="Id of the car park.", examples=["CBD_003"])
    name: str = Field(description="Display name.", examples=["Flinders Street East"])
    available_spaces: int | None = Field(description="Last known free bays, or null if never scanned.", examples=[54])
    occupied_spaces: int | None = Field(description="Last known occupied bays, or null if never scanned.", examples=[15])
    confidence_score: float | None = Field(description="Confidence of that count, or null.", examples=[0.91])
    last_updated: str | None = Field(description="When that count was made (ISO 8601), or null.",
                                     examples=["2026-11-30T06:12:44+00:00"])


class CarParkListResponse(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "count": 20, "scanned": 6, "total_available_spaces": 209, "carparks": [
            {"carpark_id": "CBD_001", "name": "Collins Street East", "available_spaces": None,
             "occupied_spaces": None, "confidence_score": None, "last_updated": None},
            {"carpark_id": "CBD_003", "name": "Flinders Street East", "available_spaces": 54,
             "occupied_spaces": 15, "confidence_score": 0.91, "last_updated": "2026-11-30T06:12:44+00:00"}]}})

    count: int = Field(description="How many car parks the platform knows.")
    scanned: int = Field(description="How many of them have a count yet.")
    total_available_spaces: int = Field(description="Free bays summed over the scanned car parks only.")
    carparks: list[CarParkStatus] = Field(description="Every car park, with its last known count if it has one.")


class ActiveUsersResponse(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": {
        "window_seconds": 30, "active_users": 30, "requests_in_window": 41, "as_of": "2026-11-30T06:12:44+00:00",
        "pods_counted": 3, "pods_unreachable": 0}})

    window_seconds: int = Field(description="Length of the window that was counted, in seconds.", examples=[30])
    active_users: int = Field(
        description="Distinct users across every replica that answered. This is the size of the union of "
                    "their user-id sets, never a sum of per-pod counts.")
    requests_in_window: int = Field(description="This pod's own request count, not the platform's.")
    as_of: str = Field(description="When the answer was computed (ISO 8601).")
    pods_counted: int = Field(1, description="Replicas whose log contributed, including this one.")
    pods_unreachable: int = Field(
        0, description="Replicas that did not answer in time. When above zero, `active_users` is a lower bound.")
    # Only filled for scope=local, which is the call peers make: counts cannot be added up
    # without double counting a user who reached two pods, so the sets are exchanged instead.
    uuids: list[str] | None = Field(
        None, description="The user ids themselves. Only present for `scope=local`, the call pods make to "
                          "each other, because counts cannot be added without double counting.")
