# =============================================================================
# Aether Core Orchestrator — Makefile
# =============================================================================
# Targets:
#   install        Install production dependencies
#   install-dev    Install all dependencies (prod + dev)
#   run            Start the service with Uvicorn (development mode)
#   test           Run the full test suite
#   test-cov       Run tests with coverage and generate HTML report
#   lint           Run ruff linter (check only, no fixes)
#   format         Run ruff formatter and auto-fix lint issues
#   docker-build   Build the production Docker image
#   docker-run     Run the Docker container locally
#   clean          Remove build artefacts and caches
# =============================================================================

.DEFAULT_GOAL := help
.PHONY: help install install-dev run test test-cov lint format \
        docker-build docker-run clean

# ---------------------------------------------------------------------------
# Variables
# ---------------------------------------------------------------------------
PYTHON         ?= python3
PIP            ?= $(PYTHON) -m pip
APP_MODULE     := app.main:app
HOST           ?= 0.0.0.0
PORT           ?= 8000
WORKERS        ?= 1
IMAGE_NAME     ?= aether-core-orchestrator
IMAGE_TAG      ?= latest
CONTAINER_NAME ?= aether-core-orchestrator

# ---------------------------------------------------------------------------
# Help
# ---------------------------------------------------------------------------
help:
	@echo ""
	@echo "  Aether Core Orchestrator — available make targets"
	@echo ""
	@echo "  install        Install production dependencies into the active env"
	@echo "  install-dev    Install all dependencies (prod + dev tools)"
	@echo "  run            Start the service in development mode (auto-reload)"
	@echo "  test           Run the full pytest test suite"
	@echo "  test-cov       Run tests with coverage and open the HTML report"
	@echo "  lint           Check code style with ruff (no changes made)"
	@echo "  format         Apply ruff formatter and auto-fix lint issues"
	@echo "  docker-build   Build the production Docker image"
	@echo "  docker-run     Run the Docker container on port $(PORT)"
	@echo "  clean          Remove build artefacts, caches, and compiled files"
	@echo ""

# ---------------------------------------------------------------------------
# Dependency management
# ---------------------------------------------------------------------------
install:
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements.txt

install-dev:
	$(PIP) install --upgrade pip
	$(PIP) install -r requirements-dev.txt

# ---------------------------------------------------------------------------
# Runtime
# ---------------------------------------------------------------------------
run:
	uvicorn $(APP_MODULE) \
		--host $(HOST) \
		--port $(PORT) \
		--workers $(WORKERS) \
		--reload \
		--log-level debug

run-prod:
	uvicorn $(APP_MODULE) \
		--host $(HOST) \
		--port $(PORT) \
		--workers 4 \
		--log-level info \
		--access-log

# ---------------------------------------------------------------------------
# Testing
# ---------------------------------------------------------------------------
test:
	pytest tests/ -v

test-cov:
	pytest tests/ \
		--cov=app \
		--cov-report=term-missing \
		--cov-report=html:htmlcov \
		--cov-fail-under=80 \
		-v
	@echo ""
	@echo "  HTML coverage report: htmlcov/index.html"

test-unit:
	pytest tests/unit/ -v -m unit

test-integration:
	pytest tests/integration/ -v -m integration

# ---------------------------------------------------------------------------
# Code quality
# ---------------------------------------------------------------------------
lint:
	ruff check app/ tests/

format:
	ruff format app/ tests/
	ruff check --fix app/ tests/

# ---------------------------------------------------------------------------
# Docker
# ---------------------------------------------------------------------------
docker-build:
	docker build \
		--tag $(IMAGE_NAME):$(IMAGE_TAG) \
		--build-arg BUILD_DATE=$(shell date -u +"%Y-%m-%dT%H:%M:%SZ") \
		--build-arg VERSION=$(IMAGE_TAG) \
		.

docker-run:
	docker run \
		--rm \
		--name $(CONTAINER_NAME) \
		--publish $(PORT):8000 \
		--env REDIS_URL=$${REDIS_URL:-redis://host.docker.internal:6379} \
		$(IMAGE_NAME):$(IMAGE_TAG)

# ---------------------------------------------------------------------------
# Cleanup
# ---------------------------------------------------------------------------
clean:
	find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name "*.pyc" -delete 2>/dev/null || true
	find . -type f -name "*.pyo" -delete 2>/dev/null || true
	find . -type d -name "*.egg-info" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".pytest_cache" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name "htmlcov" -exec rm -rf {} + 2>/dev/null || true
	find . -type d -name ".ruff_cache" -exec rm -rf {} + 2>/dev/null || true
	find . -type f -name ".coverage" -delete 2>/dev/null || true
	find . -type f -name "coverage.xml" -delete 2>/dev/null || true
	@echo "  Cleaned build artefacts."
