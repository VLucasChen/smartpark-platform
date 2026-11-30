---
title: SmartPark
emoji: 🅿️
colorFrom: blue
colorTo: indigo
sdk: docker
app_port: 7860
pinned: false
license: mit
short_description: Car-park occupancy service, live demo with a stand-in detector
---

# SmartPark: live demo

A live copy of the [SmartPark](https://github.com/VLucasChen/smartpark-platform) web client and API.

**This is a demo mode.** The YOLO weights were provided to me
# and cannot be published, so a stand-in
detector runs on synthetic images and the occupancy numbers are made up. The request path, caching, admission
control, error handling and operations data are the real ones.

The Space is free hardware and sleeps when idle, so the first visit can take a short while to wake it.

- Source and write-up: <https://github.com/VLucasChen/smartpark-platform>
- Project page: <https://vlucaschen.github.io/smartpark-platform/>
- API documentation: open `/docs` on this Space

This Space is two files, a `Dockerfile` that fetches the service from GitHub when it builds, and this README.
