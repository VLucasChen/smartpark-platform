"""Locust load-generation script for SmartPark.

Each simulated user gets its own uuid and behaves like a driver: mostly asks
for the best car parks (n from 1 to 10, weighted towards 3), sometimes asks for
the annotated photo of one of the car parks it was just given, and occasionally
an operator peeks at the active-user count.

Run interactively:   locust -f locust/locustfile.py --host http://<LB-IP>
Headless benchmark:  see scripts/05_benchmark.sh (uses the step-load shape below).
"""

import os
import random
import uuid
from urllib.parse import urlencode

from locust import FastHttpUser, HttpUser, LoadTestShape, between, task

FAILURE_ON_503 = os.getenv("LOCUST_503_IS_FAILURE", "1") == "1"


# Think time models a person checking an app. It also caps the load one virtual user can
# offer: with a 2 s mean and a ~0.2 s response, a user issues about 0.45 req/s, so 360 users
# can demand at most ~164 req/s no matter how fast the service is. THINK_MIN/THINK_MAX exist
# so a saturation run can lower that ceiling-setting assumption without editing the file.
THINK_MIN = float(os.getenv("THINK_MIN", "1"))
THINK_MAX = float(os.getenv("THINK_MAX", "3"))


# LOCUST_FAST=1 uses Locust's geventhttpclient-based user, several times cheaper per request than
# the requests-based one. Generating thousands of users inside the cluster needs it, or the load
# generator becomes the limit it is meant to measure. The task mix is identical either way.
_Base = FastHttpUser if os.getenv("LOCUST_FAST", "0") == "1" else HttpUser


class ParkingUser(_Base):
    wait_time = between(THINK_MIN, THINK_MAX)

    def on_start(self):
        self.uuid = f"user-{uuid.uuid4()}"
        self.known_ids: list[str] = []

    @task(8)
    def find_carparks(self):
        # The distribution is weighted towards a typical request (n=3) but deliberately
        # includes the maximum (n=10, i.e. 2n=20 images). An earlier version stopped at 5
        # and therefore never exercised the worst case — which is why an OOM on large
        # requests survived a full 1/2/4/8 benchmark undetected. A load model that cannot
        # reach the boundary cannot validate behaviour at the boundary.
        n = random.choice([1, 2, 3, 3, 3, 4, 5, 10])
        # The query string is built here rather than passed as params, which only the
        # requests-based client accepts.
        with self.client.get("/api/find-carparks?" + urlencode({"uuid": self.uuid, "n": n}),
                             name="/api/find-carparks", catch_response=True) as r:
            if r.status_code == 200:
                body = r.json()
                if body.get("status") != "success":
                    r.failure(f"status={body.get('status')} msg={body.get('msg')}")
                else:
                    self.known_ids = [x["carpark_id"] for x in body["results"]] or self.known_ids
            elif r.status_code == 503 and not FAILURE_ON_503:
                r.success()          # load-shedding counted as "handled" if the operator prefers
            else:
                r.failure(f"HTTP {r.status_code}")

    @task(2)
    def annotate_carpark(self):
        if not self.known_ids:
            return
        cid = random.choice(self.known_ids)
        with self.client.get("/api/annotate-carpark?" + urlencode({"carpark_id": cid}),
                             name="/api/annotate-carpark", catch_response=True) as r:
            if r.status_code == 200 and r.json().get("image_base64") or r.status_code == 503 and not FAILURE_ON_503:
                r.success()
            else:
                r.failure(f"HTTP {r.status_code}")

    @task(1)
    def operator_active_users(self):
        self.client.get("/api/ops/active-users", name="/api/ops/active-users")


if os.getenv("LOCUST_SHAPE", "") == "step":
    class StepLoadShape(LoadTestShape):
        """Ramp users in fixed steps so the benchmark can find the 'maximum users'
        each pod configuration sustains (see scripts/plot_results.py)."""

        step_users = int(os.getenv("STEP_USERS", "10"))
        step_seconds = int(os.getenv("STEP_SECONDS", "60"))
        max_users = int(os.getenv("MAX_USERS", "120"))
        spawn_rate = float(os.getenv("SPAWN_RATE", "10"))
        # START_USERS lets a large configuration begin near where it gets interesting instead of
        # spending its first steps far below capacity. The default reproduces the original shape.
        start_users = int(os.getenv("START_USERS", str(step_users)))
        # One extra step is held at max_users, as before.
        steps = (max_users - start_users) // step_users + 2

        def tick(self):
            run_time = self.get_run_time()
            if run_time > self.step_seconds * self.steps:
                return None
            step = int(run_time // self.step_seconds)
            return min(self.start_users + step * self.step_users, self.max_users), self.spawn_rate
