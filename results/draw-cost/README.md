# What does drawing a picture cost against an inference?

Evidence for [EXPERIMENTS.md](../../docs/EXPERIMENTS.md), section 9.

- `bench_draw.py` (tidied for lint after the run; same steps and values) runs the model on 30 of the camera images (1280x720) twice each, at the deployed input size and
  threshold (imgsz 448, confidence 0.40), one torch thread, and times separately the inference and the drawing,
  JPEG (quality 80) and base64 that `app/services/detector.py` does when asked to annotate.
- `output.txt` is what it printed, run in the service image (`v17`) under Docker on one `e2-standard-4` VM, the
  GKE node type: once with `--cpus=1`, a 1-CPU quota like the pod's, and once with `--cpuset-cpus=0`, one whole
  core and no quota.

| | Inference, median | Drawing + JPEG + base64, median (p90) | Share |
|---|---|---|---|
| One whole core | 389 ms | 20.9 ms (28.0) | 5.4% |
| 1-CPU quota | 776 ms | 29.1 ms (92.7) | 3.8% |

Not measured in a pod. With one whole core the inference time is close to the 351 ms measured in a pod in section 3;
under Docker's 1-CPU quota it was twice that, which section 3's pod, under the same quota, was not. Why was not
looked into. A first run at imgsz 640 and confidence 0.25, the library defaults rather than the deployed values, was
discarded. The VM was created with a deletion after 30 minutes set in Google Cloud and deleted by hand after the run.
