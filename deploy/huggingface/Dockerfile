# Hugging Face Space for the SmartPark live demo.
#
# This is the only code file in the Space. It pulls the service from the public GitHub
# repository at build time, so the Space never holds a second copy of the code. Pin REF to a
# tag or commit to freeze what is deployed; "main" follows the repository.
#
# The demo runs the stand-in detector on synthetic images: the YOLO weights were provided to me
# and cannot be published, and the page says so in a banner.
FROM python:3.12-slim

ARG REPO=https://github.com/VLucasChen/smartpark-platform.git
ARG REF=main

RUN apt-get update && apt-get install -y --no-install-recommends git \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --create-home --uid 1000 user

# Spaces run the container as UID 1000.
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

EXPOSE 7860
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "7860", "--no-access-log"]
