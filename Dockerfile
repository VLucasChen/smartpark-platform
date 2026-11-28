# syntax=docker/dockerfile:1.6
# ---------------------------------------------------------------------------
# Stage 1 – builder: install the CPU-only PyTorch wheel + deps into a venv.
# Keeping this separate lets the runtime image skip pip, compilers and caches.
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS builder
ENV PIP_NO_CACHE_DIR=1 PIP_DISABLE_PIP_VERSION_CHECK=1
RUN python -m venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"
# CPU wheels are ~5x smaller than the default CUDA build on PyPI.
RUN pip install --index-url https://download.pytorch.org/whl/cpu torch==2.14.0 torchvision==0.29.0
COPY requirements.txt .
RUN pip install -r requirements.txt \
 && find /opt/venv -name "*.pyc" -delete \
 && find /opt/venv -name "__pycache__" -type d -exec rm -rf {} + \
 && rm -rf /opt/venv/lib/python3.12/site-packages/torch/test \
           /opt/venv/lib/python3.12/site-packages/torch/include

# ---------------------------------------------------------------------------
# Stage 2 – runtime: slim base + the venv + our code.  NO model weights and NO
# dataset are baked in: they are mounted at /models and /data at runtime
# (Kubernetes init container pulls them from GCS – see k8s/deployment.yaml).
# ---------------------------------------------------------------------------
FROM python:3.12-slim AS runtime
# libgl1/libglib2.0 are needed by opencv (an ultralytics dependency).
RUN apt-get update && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 app
COPY --from=builder /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 \
    YOLO_CONFIG_DIR=/tmp/yolo \
    MPLCONFIGDIR=/tmp/matplotlib \
    OMP_NUM_THREADS=1 MKL_NUM_THREADS=1 \
    SMARTPARK_MODEL_PATH=/models/model.pt \
    SMARTPARK_IMAGES_DIR=/data/images
WORKDIR /srv
COPY --chown=app:app app ./app
USER 1000
EXPOSE 8000
# One uvicorn process per pod: Kubernetes replicas are the scaling unit, which
# keeps CPU accounting / HPA maths simple (1 pod ≈ 1 vCPU of inference).
# --timeout-graceful-shutdown must exceed the slowest request the API accepts, or a
# rollout truncates work that would have finished. Measured worst case is 8.6 s (cold
# cache, n=10, 20 images), so 10 s left only 1.16x and 20 s gives 2.3x. The window is an
# upper bound, not a delay: uvicorn exits as soon as in-flight requests finish, so a
# larger value costs nothing when nothing is in flight.
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-access-log", "--timeout-graceful-shutdown", "20"]
