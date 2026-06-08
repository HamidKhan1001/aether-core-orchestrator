"""
app/api/v1/endpoints/health.py
--------------------------------
Health-check endpoint for the Aether Core Orchestrator.

``GET /v1/health`` returns a JSON document summarising the operational
status of the service and its critical dependencies (Redis).

Response schema
---------------
.. code-block:: json

    {
      "status": "healthy",
      "engine": "aether-core-orchestrator",
      "version": "1.0.0",
      "uptime_seconds": 42.7,
      "active_connections": 3,
      "redis_status": "ok"
    }

Status values
~~~~~~~~~~~~~
* ``"healthy"``   — all checks passed.
* ``"degraded"``  — the service is running but at least one dependency is
  impaired.

HTTP status codes
~~~~~~~~~~~~~~~~~
* ``200 OK``      — healthy or degraded (both are non-fatal).
* ``503 Service Unavailable`` — reserved for future circuit-breaker
  integration.
"""

from __future__ import annotations

import time
from typing import Annotated, Any

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, Request, status
from fastapi.responses import JSONResponse

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.services.connection_manager import mesh_connection_manager

log = get_logger(__name__)

router = APIRouter()

# ---------------------------------------------------------------------------
# Module-level boot timestamp for uptime calculation
# ---------------------------------------------------------------------------
_BOOT_TIME: float = time.monotonic()


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.get(
    "/health",
    summary="Service health check",
    description=(
        "Returns the operational status of the orchestrator and its "
        "dependencies.  Suitable for use as a Kubernetes liveness and "
        "readiness probe target."
    ),
    response_description="Health status document.",
    status_code=status.HTTP_200_OK,
    tags=["Operations"],
)
async def health_check(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> JSONResponse:
    """
    Perform a live health check and return a status document.

    Steps
    -----
    1. Ping Redis — attempt ``PING`` via the shared async client stored in
       ``app.state.redis``.
    2. Count active WebSocket sessions via the connection manager.
    3. Compute service uptime.
    4. Aggregate results and return ``200 OK``.
    """
    redis_status: str = "ok"
    overall_status: str = "healthy"

    # -- Redis ping ----------------------------------------------------------
    redis_client: aioredis.Redis | None = getattr(request.app.state, "redis", None)
    if redis_client is None:
        redis_status = "unavailable"
        overall_status = "degraded"
        log.warning("health_check_redis_client_missing")
    else:
        try:
            pong = await redis_client.ping()
            if not pong:
                redis_status = "no_pong"
                overall_status = "degraded"
        except Exception as exc:
            redis_status = "error"
            overall_status = "degraded"
            log.warning(
                "health_check_redis_ping_failed",
                error=str(exc),
            )

    # -- Active WebSocket connections ----------------------------------------
    active_connections: int = await mesh_connection_manager.get_active_count()

    # -- Uptime --------------------------------------------------------------
    uptime_seconds: float = round(time.monotonic() - _BOOT_TIME, 3)

    payload: dict[str, Any] = {
        "status": overall_status,
        "engine": settings.APP_NAME,
        "version": settings.VERSION,
        "uptime_seconds": uptime_seconds,
        "active_connections": active_connections,
        "redis_status": redis_status,
    }

    log.debug(
        "health_check_complete",
        status=overall_status,
        redis_status=redis_status,
        active_connections=active_connections,
        uptime_seconds=uptime_seconds,
    )

    http_status = (
        status.HTTP_200_OK
        if overall_status == "healthy"
        else status.HTTP_200_OK  # degraded is still 200; clients can inspect body
    )
    return JSONResponse(content=payload, status_code=http_status)
