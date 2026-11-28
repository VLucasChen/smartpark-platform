# Common tasks. `make demo` needs no cloud account, no GPU and no model weights.
PYTHON ?= python3
VENV   := .venv
BIN    := $(VENV)/bin

.PHONY: help install test lint demo load docker clean
help:
	@echo "make install  create .venv with the light dependencies"
	@echo "make test     run the test suite"
	@echo "make lint     run ruff"
	@echo "make demo     serve the API on :8000 with the fake detector and synthetic images"
	@echo "make load     60 s Locust run against \$$HOST (default http://localhost:8000)"
	@echo "make docker   build the production image (CPU torch, no weights)"

$(VENV)/.installed: requirements-dev.txt requirements-demo.txt
	$(PYTHON) -m venv $(VENV)
	$(BIN)/pip install -q -r requirements-dev.txt
	touch $@

install: $(VENV)/.installed

test: install
	$(BIN)/python -m pytest -q

lint: install
	$(BIN)/ruff check .

demo_data/images:
	$(PYTHON) scripts/make_demo_images.py demo_data/images

demo: install demo_data/images
	@echo "Swagger:   http://localhost:8000/docs"
	@echo "Dashboard: http://localhost:8000/api/ops/dashboard   (results are random: fake detector)"
	SMARTPARK_DETECTOR_BACKEND=fake SMARTPARK_CAMERA_MODE=local \
	SMARTPARK_IMAGES_DIR=demo_data/images $(BIN)/uvicorn app.main:app --port 8000

HOST ?= http://localhost:8000
load: install
	LOCUST_SHAPE=step STEP_USERS=20 STEP_SECONDS=20 MAX_USERS=60 SPAWN_RATE=20 \
	$(BIN)/locust -f locust/locustfile.py --host $(HOST) --headless --only-summary \
	--exit-code-on-error 0 --run-time 60s

docker:
	docker build -t smartpark-api .

clean:
	rm -rf $(VENV) demo_data .pytest_cache .ruff_cache
