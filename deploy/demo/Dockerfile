# Live demo image, for Google Cloud Run or any host that runs a container.
#
# It pulls the service from the public GitHub repository at build time, so this folder never
# holds a second copy of the code. Pin REF to a tag or commit to freeze what is deployed;
# "main" follows the repository.
#
# The demo runs the stand-in detector on synthetic images: the YOLO weights were provided to me
# and cannot be published, and the page says so in a banner.
FROM python:3.12-slim

ARG REPO=https://github.com/VLucasChen/smartpark-platform.git
ARG REF=main

RUN apt-get update && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 user \
 && mkdir /home/user/app && chown user:user /home/user/app

# WORKDIR alone would create the directory as root, and the clone below runs as UID 1000.
USER 1000
ENV HOME=/home/user PATH=/home/user/.local/bin:$PATH \
    PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1 MPLCONFIGDIR=/tmp/matplotlib
WORKDIR /home/user/app

RUN git clone --depth 1 --branch "$REF" "$REPO" src \
 && cp -r src/app src/requirements-demo.txt src/scripts . \
 && rm -rf src \
 && pip install --no-cache-dir -r requirements-demo.txt \
 && python scripts/make_demo_images.py demo_images

ENV SMARTPARK_DETECTOR_BACKEND=fake \
    SMARTPARK_CAMERA_MODE=local \
    SMARTPARK_IMAGES_DIR=/home/user/app/demo_images \
    SMARTPARK_LOG_LEVEL=WARNING

# Cloud Run supplies PORT; 8080 is the default elsewhere.
EXPOSE 8080
CMD ["sh", "-c", "exec uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8080} --no-access-log"]
