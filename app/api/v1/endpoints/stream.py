"""
app/api/v1/endpoints/stream.py
--------------------------------
WebSocket mesh-stream endpoint for the Aether Core Orchestrator.

Protocol
--------
Clients connect to ``ws[s]://<host>/v1/mesh/stream/{session_id}`` and
enter a full-duplex receive/send loop:

1. **Client → Server** — UTF-8 JSON text frames conforming to the
   :class:`~app.models.context.ContextFrame` schema.

2. **Server → Client (ACK)** — JSON-serialised :class:`~app.models.context.AckResponse`
   when a frame passes validation and is persisted.

3. **Server → Client (REJECT)** — JSON-serialised
   :class:`~app.models.context.ErrorResponse` when a frame fails validation or
   an internal error occurs.

Connection constraints
----------------------
* A ``session_id`` already in use will be refused with
  ``WS_1008_POLICY_VIOLATION``.
* The service-wide ``MAX_CONNECTIONS`` cap is enforced; connections that
  would exceed it are refused with ``WS_1008_POLICY_VIOLATION``.
* Any unhandled exception closes the socket with ``WS_1011_INTERNAL_ERROR``.

Cleanup
-------
The :class:`~app.services.connection_manager.MeshConnectionManager` is
always invoked in the ``finally`` block so that a session is deregistered
regardless of how the connection terminates (clean close, client error,
server error, or network drop).
"""

from __future__ import annotations

from typing import Annotated

import redis.asyncio as aioredis
from fastapi import APIRouter, Depends, Path, Request, WebSocket, WebSocketDisconnect
from starlette.websockets import WebSocketState

from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.middleware.telemetry import (
    record_frame_processed,
    record_frame_rejected,
    record_ws_connect,
    record_ws_disconnect,
)
from app.models.context import ErrorResponse, FrameState
from app.services.connection_manager import mesh_connection_manager
from app.services.frame_processor import FrameProcessor, build_error_response

log = get_logger(__name__)

router = APIRouter()

# WebSocket close codes (RFC 6455)
_WS_POLICY_VIOLATION = 1008
_WS_INTERNAL_ERROR = 1011


# ---------------------------------------------------------------------------
# Endpoint
# ---------------------------------------------------------------------------


@router.websocket("/mesh/stream/{session_id}")
async def mesh_stream(
    websocket: WebSocket,
    session_id: Annotated[
        str,
        Path(
            title="Session ID",
            description=(
                "Unique identifier for this client session.  Must be globally "
                "unique across the mesh at any given time."
            ),
            min_length=1,
            max_length=256,
        ),
    ],
    settings: Annotated[Settings, Depends(get_settings)],
    request: Request = None,  # type: ignore[assignment]
) -> None:
    """
    WebSocket endpoint — handles the full lifecycle of a single mesh session.

    The endpoint function is intentionally kept thin: it delegates
    connection management to :class:`~app.services.connection_manager.MeshConnectionManager`
    and frame logic to :class:`~app.services.frame_processor.FrameProcessor`.

    Parameters
    ----------
    websocket:
        The raw WebSocket connection provided by FastAPI/Starlette.
    session_id:
        Unique session identifier extracted from the URL path.
    settings:
        Injected application settings.
    request:
        The underlying HTTP request (used to access ``app.state.redis``).
    """
    # Retrieve the shared Redis client from application state.
    # The client is set during the lifespan startup event in main.py.
    redis_client: aioredis.Redis | None = getattr(
        websocket.app.state, "redis", None
    )

    if redis_client is None:
        log.error(
            "ws_redis_client_unavailable",
            session_id=session_id,
        )
        await websocket.close(code=_WS_INTERNAL_ERROR)
        return

    processor = FrameProcessor(redis_client=redis_client)

    # -- Register connection -------------------------------------------------
    connected: bool = await mesh_connection_manager.connect(session_id, websocket)
    if not connected:
        # accept() was NOT called yet (connection was refused by the manager).
        # We must accept then immediately close with a policy-violation code.
        try:
            await websocket.accept()
        except Exception:
            pass
        await websocket.close(code=_WS_POLICY_VIOLATION)
        log.warning(
            "ws_connection_refused",
            session_id=session_id,
            reason="session_collision_or_capacity",
        )
        return

    record_ws_connect()
    log.info(
        "ws_session_opened",
        session_id=session_id,
    )

    try:
        # -- Main receive / process loop ------------------------------------
        while True:
            try:
                raw_text: str = await websocket.receive_text()
            except WebSocketDisconnect as exc:
                log.info(
                    "ws_client_disconnected",
                    session_id=session_id,
                    close_code=exc.code,
                    reason=exc.reason or "client_close",
                )
                break

            # Validate ---------------------------------------------------------
            frame = processor.validate_frame(raw_text)
            if frame is None:
                error_resp: ErrorResponse = build_error_response(
                    code="VALIDATION_ERROR",
                    message=(
                        "The submitted frame is not valid JSON or does not "
                        "conform to the ContextFrame schema.  Check payload "
                        "types and required fields."
                    ),
                )
                await _safe_send_json(websocket, error_resp.model_dump(mode="json"))
                record_frame_rejected("VALIDATION_ERROR")
                log.warning(
                    "ws_frame_rejected",
                    session_id=session_id,
                    reason="validation_error",
                )
                continue  # Keep the connection open — do not close on bad frame.

            # Ensure the session_id in the frame matches the URL parameter.
            # Clients may omit session_id (it will be auto-populated by the
            # model default); if they supply one it must match.
            if frame.session_id and frame.session_id != session_id:
                error_resp = build_error_response(
                    code="SESSION_ID_MISMATCH",
                    message=(
                        f"Frame session_id '{frame.session_id}' does not match "
                        f"the URL session_id '{session_id}'."
                    ),
                )
                await _safe_send_json(websocket, error_resp.model_dump(mode="json"))
                record_frame_rejected("SESSION_ID_MISMATCH")
                continue

            # Override with the authoritative session_id from the URL path.
            frame = frame.model_copy(update={"session_id": session_id})

            # Process ---------------------------------------------------------
            try:
                ack = await processor.process_frame(session_id=session_id, frame=frame)
                await _safe_send_json(websocket, ack.model_dump(mode="json"))
                record_frame_processed(session_id=session_id)
                log.debug(
                    "ws_frame_acked",
                    session_id=session_id,
                    frame_id=frame.frame_id,
                    payload_count=len(frame.payloads),
                )
            except RuntimeError as exc:
                error_resp = build_error_response(
                    code="REDIS_UNAVAILABLE",
                    message=f"Frame could not be persisted: {exc}",
                )
                await _safe_send_json(websocket, error_resp.model_dump(mode="json"))
                record_frame_rejected("REDIS_UNAVAILABLE")
                log.error(
                    "ws_frame_processing_error",
                    session_id=session_id,
                    frame_id=frame.frame_id,
                    error=str(exc),
                    exc_info=True,
                )

    except Exception as exc:
        # Catch-all for unexpected errors — log them and close cleanly.
        log.error(
            "ws_unhandled_exception",
            session_id=session_id,
            error=str(exc),
            exc_info=True,
        )
        if websocket.client_state != WebSocketState.DISCONNECTED:
            await websocket.close(code=_WS_INTERNAL_ERROR)

    finally:
        await mesh_connection_manager.disconnect(session_id)
        record_ws_disconnect()
        log.info(
            "ws_session_closed",
            session_id=session_id,
        )


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

async def _safe_send_json(websocket: WebSocket, payload: dict) -> None:
    """
    Send a JSON payload to *websocket*, swallowing errors that arise from
    trying to write to an already-closed or half-closed connection.
    """
    try:
        if websocket.client_state != WebSocketState.DISCONNECTED:
            await websocket.send_json(payload)
    except Exception as exc:
        log.warning(
            "ws_send_json_failed",
            error=str(exc),
        )
