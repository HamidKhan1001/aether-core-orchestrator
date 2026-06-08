"""
app/middleware/telemetry.py
----------------------------
Prometheus-based telemetry middleware for the Aether Core Orchestrator.

Metrics exposed
---------------
``aether_http_requests_total``
    Counter — total HTTP requests labelled by ``method``, ``path``, and
    ``status_code``.

``aether_http_request_duration_seconds``
    Histogram — HTTP request latency in seconds labelled by ``method`` and
    ``path``.

``aether_websocket_connections_active``
    Gauge — instantaneous count of active WebSocket connections.

``aether_websocket_connections_total``
    Counter — total WebSocket connections established since boot.

``aether_frames_processed_total``
    Counter — total ContextFrames successfully processed, labelled by
    ``session_id``.

``aether_frames_rejected_total``
    Counter — total ContextFrames rejected (validation or processing errors),
    labelled by ``error_code``.

All metrics are registered on the default ``prometheus_client`` registry and
served via a dedicated ``GET /metrics`` endpoint added to the FastAPI router.
"""

from __future__ import annotations

import time
from typing import Callable

from fastapi import FastAPI, Request, Response
from prometheus_client import (
    CONTENT_TYPE_LATEST,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.routing import Match
from starlette.types import ASGIApp

from app.core.logging import get_logger

log = get_logger(__name__)

# ---------------------------------------------------------------------------
# Metric definitions
# ---------------------------------------------------------------------------

HTTP_REQUESTS_TOTAL = Counter(
    "aether_http_requests_total",
    "Total number of HTTP requests handled by the orchestrator.",
    labelnames=["method", "path", "status_code"],
)

HTTP_REQUEST_DURATION_SECONDS = Histogram(
    "aether_http_request_duration_seconds",
    "HTTP request processing duration in seconds.",
    labelnames=["method", "path"],
    buckets=(0.005, 0.01, 0.025, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0),
)

WS_CONNECTIONS_ACTIVE = Gauge(
    "aether_websocket_connections_active",
    "Number of currently active WebSocket connections.",
)

WS_CONNECTIONS_TOTAL = Counter(
    "aether_websocket_connections_total",
    "Total number of WebSocket connections established since service start.",
)

FRAMES_PROCESSED_TOTAL = Counter(
    "aether_frames_processed_total",
    "Total number of ContextFrames successfully processed.",
    labelnames=["session_id"],
)

FRAMES_REJECTED_TOTAL = Counter(
    "aether_frames_rejected_total",
    "Total number of ContextFrames rejected due to validation or processing errors.",
    labelnames=["error_code"],
)


# ---------------------------------------------------------------------------
# Convenience recording helpers (imported by other modules)
# ---------------------------------------------------------------------------

def record_frame_processed(session_id: str, count: int = 1) -> None:
    """Increment the processed-frames counter for *session_id*."""
    FRAMES_PROCESSED_TOTAL.labels(session_id=session_id).inc(count)


def record_frame_rejected(error_code: str, count: int = 1) -> None:
    """Increment the rejected-frames counter for *error_code*."""
    FRAMES_REJECTED_TOTAL.labels(error_code=error_code).inc(count)


def record_ws_connect() -> None:
    """Increment both the active gauge and the total connection counter."""
    WS_CONNECTIONS_ACTIVE.inc()
    WS_CONNECTIONS_TOTAL.inc()


def record_ws_disconnect() -> None:
    """Decrement the active connection gauge."""
    WS_CONNECTIONS_ACTIVE.dec()


# ---------------------------------------------------------------------------
# ASGI middleware
# ---------------------------------------------------------------------------

class TelemetryMiddleware(BaseHTTPMiddleware):
    """
    ASGI middleware that instruments every HTTP request with Prometheus
    counters and histograms.

    WebSocket upgrade requests are excluded from duration tracking (they
    are long-lived connections, not short-lived request/response cycles)
    but are counted in ``aether_http_requests_total`` when they complete.

    Parameters
    ----------
    app:
        The inner ASGI application.
    """

    def __init__(self, app: ASGIApp) -> None:
        super().__init__(app)

    async def dispatch(self, request: Request, call_next: Callable) -> Response:
        # Resolve the templated route path (e.g. /v1/mesh/stream/{session_id})
        # rather than the concrete path to keep cardinality manageable.
        path = self._resolve_route_path(request)
        method = request.method

        start_time = time.perf_counter()
        status_code = 500  # default in case of unhandled exception

        try:
            response: Response = await call_next(request)
            status_code = response.status_code
            return response
        except Exception as exc:
            log.error(
                "unhandled_request_exception",
                path=path,
                method=method,
                error=str(exc),
                exc_info=True,
            )
            raise
        finally:
            duration = time.perf_counter() - start_time
            HTTP_REQUESTS_TOTAL.labels(
                method=method,
                path=path,
                status_code=str(status_code),
            ).inc()
            # Only record duration for regular HTTP requests.
            if not self._is_websocket(request):
                HTTP_REQUEST_DURATION_SECONDS.labels(
                    method=method,
                    path=path,
                ).observe(duration)

    @staticmethod
    def _resolve_route_path(request: Request) -> str:
        """
        Return the matched route template string, falling back to the
        raw path when no route matches (e.g. 404 responses).
        """
        for route in request.app.routes:
            match, _ = route.matches(request.scope)
            if match == Match.FULL:
                return getattr(route, "path", request.url.path)
        return request.url.path

    @staticmethod
    def _is_websocket(request: Request) -> bool:
        return request.scope.get("type") == "websocket"


# ---------------------------------------------------------------------------
# /metrics endpoint factory
# ---------------------------------------------------------------------------

def create_metrics_endpoint(app: FastAPI) -> None:
    """
    Register a ``GET /metrics`` route on *app* that serves the default
    Prometheus registry in the ``text/plain; version=0.0.4`` exposition
    format expected by Prometheus scrapers.

    Parameters
    ----------
    app:
        The :class:`~fastapi.FastAPI` instance to register the route on.
    """

    @app.get(
        "/metrics",
        include_in_schema=False,
        response_class=Response,
        summary="Prometheus metrics endpoint",
    )
    async def metrics() -> Response:
        data = generate_latest()
        return Response(
            content=data,
            media_type=CONTENT_TYPE_LATEST,
        )

    log.debug("prometheus_metrics_endpoint_registered", path="/metrics")
