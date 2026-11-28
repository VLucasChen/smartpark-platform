"""Locust load-generation script for SmartPark.

Each simulated user gets its own uuid and behaves like a driver: mostly asks
for the best car parks (n between 1 and 5), sometimes asks for the annotated
photo of one of the car parks it was just given, and occasionally an operator
peeks at the active-user count.

Run interactively:   locust -f locust/locustfile.py --host http://<LB-IP>
Headless benchmark:  see scripts/benchmark.sh (uses the step-load shape below).
"""

import os
import random
import uuid

from locust import HttpUser, LoadTestShape, between, task

FAILURE_ON_503 = os.getenv("LOCUST_503_IS_FAILURE", "1") == "1"


# Think time models a person checking an app. It also caps the load one virtual user can
# offer: with a 2 s mean and a ~0.2 s response, a user issues about 0.45 req/s, so 360 users
# can demand at most ~164 req/s no matter how fast the service is. THINK_MIN/THINK_MAX exist
# so a saturation run can lower that ceiling-setting assumption without editing the file.
THINK_MIN = float(os.getenv("THINK_MIN", "1"))
THINK_MAX = float(os.getenv("THINK_MAX", "3"))


class ParkingUser(HttpUser):
    wait_time = between(THINK_MIN, THINK_MAX)

    def on_start(self):
        self.uuid = f"user-{uuid.uuid4()}"
        self.known_ids: list[str] = []

    @task(8)
    def find_carparks(self):
        # The distribution is weighted towards the documented example (n=3) but deliberately
        # includes the maximum (n=10, i.e. 2n=20 images). An earlier version stopped at 5
        # and therefore never exercised the worst case — which is why an OOM on large
        # requests survived a full 1/2/4/8 benchmark undetected. A load model that cannot
        # reach the boundary cannot validate behaviour at the boundary.
        n = random.choice([1, 2, 3, 3, 3, 4, 5, 10])
        with self.client.get("/api/find-carparks", params={"uuid": self.uuid, "n": n},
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
        with self.client.get("/api/annotate-carpark", params={"carpark_id": cid},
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

        def tick(self):
            run_time = self.get_run_time()
            step = int(run_time // self.step_seconds) + 1
            users = min(step * self.step_users, self.max_users)
            if run_time > self.step_seconds * (self.max_users // self.step_users + 1):
                return None
            return users, self.spawn_rate
