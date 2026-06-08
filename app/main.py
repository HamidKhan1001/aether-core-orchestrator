"""
app/main.py
-----------
Application factory for the Aether Core Orchestrator.

``create_app()`` is the single entry-point used by:

* **Uvicorn** at runtime:  ``uvicorn app.main:app``
* **pytest** fixtures that need a test client.

Lifecycle
---------
The ``lifespan`` async context manager handles:

1. **Startup** — initialise the async Redis connection pool and store it on
   ``app.state.redis``.
2. **Shutdown** — flush pending I/O and close the Redis connection pool.

Middleware stack (applied in registration order)
-------------------------------------------------
1. :class:`~app.middleware.telemetry.TelemetryMiddleware` — Prometheus
   counters / histograms for every HTTP request.
2. :class:`~starlette.middleware.cors.CORSMiddleware` — cross-origin
   resource sharing policy from settings.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from typing import AsyncIterator

import redis.asyncio as aioredis
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.v1.router import v1_router
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from app.middleware.telemetry import TelemetryMiddleware, create_metrics_endpoint

# Logging is configured before the first import of any module that emits
# log records so that all records use the correct handlers.
_settings = get_settings()
configure_logging(level=_settings.LOG_LEVEL)

log = get_logger(__name__)


# ---------------------------------------------------------------------------
# Lifespan
# ---------------------------------------------------------------------------


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """
    Async context manager that owns the full service lifetime.

    Resources allocated here are stored on ``application.state`` so that
    endpoints and middleware can access them via ``request.app.state``.
    """
    settings = get_settings()

    # -- Startup ------------------------------------------------------------
    log.info(
        "orchestrator_starting",
        app=settings.APP_NAME,
        version=settings.VERSION,
        debug=settings.DEBUG,
        redis_url=settings.REDIS_URL,
        redis_db=settings.REDIS_DB,
    )

    redis_kwargs: dict = {
        "db": settings.REDIS_DB,
        "decode_responses": False,   # raw bytes; FrameProcessor handles decoding
        "max_connections": settings.MAX_CONNECTIONS,
        "socket_connect_timeout": 5,
        "socket_keepalive": True,
        "retry_on_timeout": True,
    }
    if settings.REDIS_PASSWORD:
        redis_kwargs["password"] = settings.REDIS_PASSWORD

    redis_client: aioredis.Redis = aioredis.from_url(
        settings.REDIS_URL,
        **redis_kwargs,
    )

    # Perform an eager connectivity check so a mis-configured REDIS_URL
    # produces a clear startup error rather than a cryptic runtime failure.
    try:
        await redis_client.ping()
        log.info("redis_connection_established", url=settings.REDIS_URL)
    except Exception as exc:
        log.warning(
            "redis_connection_failed_at_startup",
            error=str(exc),
            hint="Service will start but Redis-dependent endpoints will degrade.",
        )

    application.state.redis = redis_client

    yield  # ← application is live and serving requests

    # -- Shutdown ------------------------------------------------------------
    log.info("orchestrator_shutting_down", app=settings.APP_NAME)
    try:
        await redis_client.aclose()
        log.info("redis_connection_closed")
    except Exception as exc:
        log.warning("redis_close_error", error=str(exc))


# ---------------------------------------------------------------------------
# Application factory
# ---------------------------------------------------------------------------


def create_app() -> FastAPI:
    """
    Construct and configure the FastAPI application.

    Returns
    -------
    FastAPI
        A fully configured application instance ready to be served by an
        ASGI server (e.g. Uvicorn, Hypercorn).
    """
    settings = get_settings()

    application = FastAPI(
        title=settings.APP_NAME,
        version=settings.VERSION,
        description=(
            "Central state machine and WebSocket handler for Project Aether — "
            "a distributed agent orchestration mesh."
        ),
        docs_url="/docs" if settings.DEBUG else None,
        redoc_url="/redoc" if settings.DEBUG else None,
        openapi_url="/openapi.json" if settings.DEBUG else None,
        lifespan=lifespan,
    )

    # -- Middleware (registration order = outermost first) ------------------
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.CORS_ORIGINS,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )
    application.add_middleware(TelemetryMiddleware)

    # -- Routers ------------------------------------------------------------
    application.include_router(v1_router, prefix="/v1")

    # -- Prometheus metrics endpoint ----------------------------------------
    create_metrics_endpoint(application)

    log.debug(
        "fastapi_app_created",
        routes=[str(route.path) for route in application.routes],  # type: ignore[union-attr]
    )

    return application


# ---------------------------------------------------------------------------
# Module-level app instance consumed by Uvicorn
# ---------------------------------------------------------------------------

app: FastAPI = create_app()
