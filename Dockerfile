# =============================================================================
# Aether Core Orchestrator — Multi-stage Dockerfile
# =============================================================================
# Stage 1 (builder)  — install Python dependencies into a prefix directory
#                       so only the compiled wheels need to be copied.
# Stage 2 (runtime)  — minimal python:3.11-slim image, non-root user,
#                       no pip / build tools in the final layer.
# =============================================================================

# ---------------------------------------------------------------------------
# Stage 1: builder
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS builder

ARG BUILD_DATE
ARG VERSION=1.0.0

LABEL org.opencontainers.image.created="${BUILD_DATE}" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.title="aether-core-orchestrator" \
      org.opencontainers.image.description="Central state machine and WebSocket handler for Project Aether."

# Install build dependencies (gcc is needed for some C-extension wheels).
RUN apt-get update \
    && apt-get install -y --no-install-recommends \
        gcc \
        libffi-dev \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /build

# Copy only the dependency manifest first to maximise Docker layer caching.
COPY requirements.txt .

# Install into an isolated prefix so Stage 2 can copy it cleanly.
RUN pip install --upgrade pip \
    && pip install \
        --no-cache-dir \
        --prefix=/install \
        -r requirements.txt


# ---------------------------------------------------------------------------
# Stage 2: runtime
# ---------------------------------------------------------------------------
FROM python:3.11-slim AS runtime

# Security: create a non-root user and group.
RUN groupadd --gid 1001 aether \
    && useradd \
        --uid 1001 \
        --gid aether \
        --no-create-home \
        --shell /sbin/nologin \
        aether

WORKDIR /app

# Copy installed packages from the builder stage.
COPY --from=builder /install /usr/local

# Copy application source code.
COPY app/ ./app/

# Ensure Python does not write .pyc files and output is unbuffered.
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app

# Drop to non-root user.
USER aether

EXPOSE 8000

# Health check — relies on curl being absent (uses Python instead).
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/v1/health')" \
    || exit 1

CMD ["uvicorn", "app.main:app", \
     "--host", "0.0.0.0", \
     "--port", "8000", \
     "--workers", "1", \
     "--log-level", "info", \
     "--access-log"]
