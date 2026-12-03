# Memory of one inference pass, reproduced in Docker, 3 December 2026

The memory figures in [docs/DECISIONS.md](../../docs/DECISIONS.md) (`max_batch_size: 6`) were measured on the
deployed pod, and the records did not say at which input size each one was taken. Two of them looked
contradictory: a 20-image pass "OOM-killed at 1.5 GiB", and a 20-image pass at imgsz 448 peaking at 1220 MiB.
This reproduction settles which input size the OOM belongs to.

**Setup.** The project's own `Dockerfile` (same Python, torch and ultralytics versions as the deployment), the
real model and the first 20 camera frames (1280 x 720), one container per case with the pod's limits: 1 CPU,
1.5 GiB and no swap. `probe.py` loads the model, warms it up as the service does, then runs the 20 frames of an
`n=10` request. It reads the container's peak memory from the cgroup (`memory.peak`). Run with
`docker build -t smartpark-memtest . && ASSETS_DIR=<folder with model/ and images/> results/memory/run.sh`.

**Result** (`output.txt`):

| Case | imgsz 448 | imgsz 640 |
|---|---|---|
| 20 frames in chunks of 6 (the service) | 954 MiB, 62% | 1075 MiB, 70% |
| 20 frames in one pass | reached the limit, survived | **killed, exit 137** |
| One process, batch raised 2, 4, ... | 16 at 91%, killed at 18 | **12 at 93%, killed at 14** |

**What it shows.** The OOM kill of a 20-image pass, and the cliff near 11 to 12 images, are what happens at
imgsz 640, the library default, and not at 448, where the service now runs. At 448 one 20-image pass is
still too close to the limit to be safe, so chunking stays.

**One model instance or two** (`probe_workers.py`, `output_workers.txt`), for `inference_workers` in
DECISIONS.md. Same image and limits, run as `python probe_workers.py 1` and `2` in the same `docker run` as
`run.sh`; readings of the container's current and peak memory:

| Stage | Memory |
|---|---|
| torch and ultralytics imported | 170 to 189 MiB |
| One instance loaded and warmed up | 567 to 585 MiB (37 to 38%) |
| Two instances loaded and warmed up | 825 to 832 MiB (54%) |
| One `n=10` request on one instance, chunks of 6, imgsz 448 | peak 889 MiB (58%) |
| Two such requests at once, one per instance | peak 1323 to 1350 MiB (86 to 88%), not killed, three runs |

Two instances fit in memory. An earlier entry in DECISIONS.md said they did not (floor 1118 MiB, one instance
1416 MiB); it did not reproduce and has been withdrawn.

**Limits.** This ran on an Apple-silicon Mac (`linux/arm64`), not on the `e2-standard-4` nodes (`amd64`). The
absolute numbers differ from the pod's: chunk 6 at 448 peaked at 954 MiB here against 851 MiB measured on the
pod. The pattern between the cases is what this establishes, not the megabytes.
