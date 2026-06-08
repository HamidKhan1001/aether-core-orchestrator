"""
app/services/connection_manager.py
-----------------------------------
Thread-safe WebSocket connection registry for the Aether mesh.

:class:`MeshConnectionManager` tracks every live WebSocket session keyed by
``session_id``.  All mutating operations are serialised through an
:class:`asyncio.Lock` to prevent race conditions under concurrent coroutine
scheduling.

Typical lifecycle::

    manager = MeshConnectionManager()

    # On new WebSocket upgrade:
    await manager.connect(session_id, websocket)

    # Send a targeted message:
    await manager.send_to(session_id, {"status": "ACK", ...})

    # Broadcast to all sessions:
    await manager.broadcast({"type": "broadcast", "data": "..."})

    # On disconnect / error:
    await manager.disconnect(session_id)
"""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import WebSocket

from app.core.config import get_settings
from app.core.logging import get_logger

log = get_logger(__name__)


class MeshConnectionManager:
    """
    Manages the set of active WebSocket connections in the Aether mesh.

    All public methods are coroutines and must be awaited.  The internal
    ``asyncio.Lock`` ensures that connection-map mutations are atomic even
    when multiple coroutines run concurrently on the same event-loop thread.
    """

    def __init__(self) -> None:
        # Maps session_id → live WebSocket instance.
        self._connections: dict[str, WebSocket] = {}
        self._lock: asyncio.Lock = asyncio.Lock()

    # ------------------------------------------------------------------
    # Connection lifecycle
    # ------------------------------------------------------------------

    async def connect(self, session_id: str, websocket: WebSocket) -> bool:
        """
        Accept an incoming WebSocket and register it under *session_id*.

        Parameters
        ----------
        session_id:
            Unique identifier for the client session (extracted from the
            URL path parameter).
        websocket:
            The :class:`~fastapi.WebSocket` instance representing the new
            connection.

        Returns
        -------
        bool
            ``True`` if the connection was registered successfully,
            ``False`` if *session_id* was already in use (the caller should
            close the socket with a policy-violation code in that case).
        """
        settings = get_settings()

        async with self._lock:
            if session_id in self._connections:
                log.warning(
                    "websocket_session_collision",
                    session_id=session_id,
                    action="rejected",
                )
                return False

            if len(self._connections) >= settings.MAX_CONNECTIONS:
                log.warning(
                    "websocket_max_connections_reached",
                    max_connections=settings.MAX_CONNECTIONS,
                    session_id=session_id,
                )
                return False

            await websocket.accept()
            self._connections[session_id] = websocket

        log.info(
            "websocket_connected",
            session_id=session_id,
            active_connections=len(self._connections),
        )
        return True

    async def disconnect(self, session_id: str) -> None:
        """
        Remove a session from the registry.

        Safe to call even if *session_id* is not currently registered
        (idempotent).

        Parameters
        ----------
        session_id:
            The session to deregister.
        """
        async with self._lock:
            websocket = self._connections.pop(session_id, None)

        if websocket is not None:
            log.info(
                "websocket_disconnected",
                session_id=session_id,
                active_connections=len(self._connections),
            )
        else:
            log.debug(
                "websocket_disconnect_noop",
                session_id=session_id,
                reason="session_not_found",
            )

    # ------------------------------------------------------------------
    # Messaging
    # ------------------------------------------------------------------

    async def send_to(self, session_id: str, message: dict[str, Any]) -> bool:
        """
        Send a JSON message to a specific session.

        Parameters
        ----------
        session_id:
            Target session identifier.
        message:
            JSON-serialisable payload to deliver.

        Returns
        -------
        bool
            ``True`` if the message was sent, ``False`` if the session is
            no longer active (the caller may choose to raise an error or
            silently discard).
        """
        async with self._lock:
            websocket = self._connections.get(session_id)

        if websocket is None:
            log.warning(
                "send_to_session_not_found",
                session_id=session_id,
            )
            return False

        try:
            await websocket.send_json(message)
            return True
        except Exception as exc:
            log.error(
                "send_to_failed",
                session_id=session_id,
                error=str(exc),
                exc_info=True,
            )
            # Remove the dead connection so future sends don't accumulate
            # stale entries.
            await self.disconnect(session_id)
            return False

    async def broadcast(self, message: dict[str, Any]) -> int:
        """
        Send a JSON message to **all** currently connected sessions.

        Dead connections are silently removed from the registry during the
        broadcast sweep.

        Parameters
        ----------
        message:
            JSON-serialisable payload to deliver to every session.

        Returns
        -------
        int
            The number of sessions that received the message successfully.
        """
        async with self._lock:
            # Snapshot the current connection map under the lock.
            snapshot: dict[str, WebSocket] = dict(self._connections)

        failed_sessions: list[str] = []
        success_count: int = 0

        for session_id, websocket in snapshot.items():
            try:
                await websocket.send_json(message)
                success_count += 1
            except Exception as exc:
                log.warning(
                    "broadcast_send_failed",
                    session_id=session_id,
                    error=str(exc),
                )
                failed_sessions.append(session_id)

        # Clean up dead sessions after the sweep (outside the inner lock
        # context to avoid deadlock in disconnect()).
        for session_id in failed_sessions:
            await self.disconnect(session_id)

        log.debug(
            "broadcast_complete",
            recipients=success_count,
            failed=len(failed_sessions),
        )
        return success_count

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    async def get_active_count(self) -> int:
        """Return the number of currently active WebSocket sessions."""
        async with self._lock:
            return len(self._connections)

    async def get_session_ids(self) -> list[str]:
        """
        Return a snapshot of all active session IDs.

        The returned list is a copy; mutations to it do not affect the
        internal registry.
        """
        async with self._lock:
            return list(self._connections.keys())

    async def is_connected(self, session_id: str) -> bool:
        """Return ``True`` if *session_id* currently has an active WebSocket."""
        async with self._lock:
            return session_id in self._connections


# ---------------------------------------------------------------------------
# Module-level singleton used by the FastAPI application.
# ---------------------------------------------------------------------------

mesh_connection_manager = MeshConnectionManager()
