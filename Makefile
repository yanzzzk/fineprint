.DEFAULT_GOAL := help
VENV   ?= .venv
PY     := $(VENV)/bin/python
PORT   ?= 8000

.PHONY: help install run test lint format check docker-build docker-run deploy smoke clean

help: ## Show this help
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F ':.*## ' '{printf "  %-14s %s\n", $$1, $$2}'

install: ## Create the virtualenv and install dev dependencies
	python3 -m venv $(VENV)
	$(PY) -m pip install --quiet --upgrade pip
	$(PY) -m pip install --quiet -r requirements-dev.txt

run: ## Run the app locally with auto-reload (http://localhost:8000)
	$(VENV)/bin/uvicorn app.main:app_factory --factory --reload --port $(PORT) --env-file .env

test: ## Run the test suite with coverage
	$(PY) -m pytest

lint: ## Lint and check formatting
	$(VENV)/bin/ruff check .
	$(VENV)/bin/ruff format --check .

format: ## Auto-format and apply safe lint fixes
	$(VENV)/bin/ruff check --fix .
	$(VENV)/bin/ruff format .

check: lint test ## Everything CI runs

docker-build: ## Build the production image
	docker build --build-arg APP_VERSION=$$(git rev-parse --short HEAD 2>/dev/null || echo dev) -t fineprint:local .

docker-run: ## Run the production image locally (http://localhost:8080)
	docker compose up --build

deploy: ## Build and deploy to Cloud Run (needs PROJECT_ID; see infra/README.md)
	./infra/scripts/deploy.sh

smoke: ## Smoke-test a running instance: make smoke URL=https://...
	./infra/scripts/smoke_test.sh $(URL)

clean: ## Remove caches and local data
	rm -rf .pytest_cache .ruff_cache .coverage coverage.xml report.xml htmlcov data
	find . -name __pycache__ -type d -prune -exec rm -rf {} +
