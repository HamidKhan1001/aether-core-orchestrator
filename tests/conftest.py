"""
tests/conftest.py
-----------------
Shared pytest fixtures for the Aether Core Orchestrator test suite.

Fixtures
--------
``event_loop``
    A module-scoped asyncio event loop shared across the entire test
    session.  Prevents the overhead of creating a new loop per test.

``mock_redis``
    An :class:`unittest.mock.AsyncMock` that mimics the
    ``redis.asyncio.Redis`` interface.  Injected into the FastAPI
    ``app.state.redis`` so that tests never require a real Redis instance.

``test_app``
    The FastAPI application with ``app.state.redis`` pre-populated with
    ``mock_redis``.

``async_client``
    An ``httpx.AsyncClient`` bound to ``test_app`` for making HTTP
    requests in integration tests.

``ws_client``
    A ``starlette.testclient.TestClient`` (synchronous) bound to
    ``test_app`` for WebSocket testing via Starlette's built-in
    ``websocket_connect`` helper.
"""

from __future__ import annotations

import asyncio
from typing import AsyncIterator, Generator
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from starlette.testclient import TestClient

from app.core.config import get_settings
from app.main import create_app


# ---------------------------------------------------------------------------
# Event loop
# ---------------------------------------------------------------------------


@pytest.fixture(scope="session")
def event_loop() -> Generator[asyncio.AbstractEventLoop, None, None]:
    """
    Session-scoped event loop.

    Using a session-scoped loop avoids the cost of spinning up a new loop
    for every test and also prevents "event loop is closed" errors when
    async fixtures are shared across tests.
    """
    policy = asyncio.get_event_loop_policy()
    loop = policy.new_event_loop()
    yield loop
    loop.close()


# ---------------------------------------------------------------------------
# Mock Redis
# ---------------------------------------------------------------------------


@pytest.fixture
def mock_redis() -> AsyncMock:
    """
    Return an ``AsyncMock`` that exposes the Redis command interface used
    by :class:`~app.services.frame_processor.FrameProcessor` and the health
    endpoint.

    Defaults
    ~~~~~~~~
    * ``ping()`` → ``True``
    * ``get()`` → ``None``
    * ``pipeline().__aenter__()`` → a pipeline mock whose ``execute()``
      returns ``[1, True, 1, True, "OK"]`` (lpush, expire, incr, expire, set).
    """
    client = AsyncMock()

    # ping
    client.ping.return_value = True

    # get (frame count / state)
    client.get.return_value = None

    # set (frame state)
    client.set.return_value = True

    # Pipeline (used in process_frame)
    pipeline_mock = AsyncMock()
    pipeline_mock.lpush = AsyncMock(return_value=pipeline_mock)
    pipeline_mock.expire = AsyncMock(return_value=pipeline_mock)
    pipeline_mock.incr = AsyncMock(return_value=pipeline_mock)
    pipeline_mock.set = AsyncMock(return_value=pipeline_mock)
    pipeline_mock.execute = AsyncMock(return_value=[1, True, 1, True, "OK"])
    pipeline_mock.__aenter__ = AsyncMock(return_value=pipeline_mock)
    pipeline_mock.__aexit__ = AsyncMock(return_value=False)
    client.pipeline.return_value = pipeline_mock

    # aclose
    client.aclose = AsyncMock()

    return client


# ---------------------------------------------------------------------------
# Application with mocked Redis
# ---------------------------------------------------------------------------


@pytest.fixture
def test_app(mock_redis: AsyncMock):
    """
    Return a FastAPI application instance with ``app.state.redis`` set to
    ``mock_redis``.

    The lifespan is bypassed so that tests do not attempt a real Redis
    connection.
    """
    # Clear the settings LRU cache to ensure a clean configuration.
    get_settings.cache_clear()

    application = create_app()
    application.state.redis = mock_redis
    return application


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def async_client(test_app) -> AsyncIterator[AsyncClient]:
    """
    Yield an ``httpx.AsyncClient`` bound to ``test_app``.

    The ``base_url`` is set to ``http://testserver`` to satisfy httpx's
    requirement for a fully-qualified base URL.
    """
    transport = ASGITransport(app=test_app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client


# ---------------------------------------------------------------------------
# Synchronous WebSocket test client
# ---------------------------------------------------------------------------


@pytest.fixture
def ws_client(test_app) -> Generator[TestClient, None, None]:
    """
    Yield a Starlette ``TestClient`` wrapping ``test_app``.

    Starlette's ``TestClient`` runs the ASGI app in a background thread
    and exposes a synchronous ``websocket_connect`` context manager, which
    is the most reliable approach for WebSocket integration tests in pytest.
    """
    with TestClient(test_app, raise_server_exceptions=True) as client:
        yield client
