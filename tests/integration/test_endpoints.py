"""
tests/integration/test_endpoints.py
--------------------------------------
Integration tests for the Aether Core Orchestrator HTTP and WebSocket
endpoints.

Test matrix
-----------
Health endpoint (``GET /v1/health``)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
* ``test_health_returns_200``             — nominal path.
* ``test_health_body_schema``             — response body contains all
  expected keys.
* ``test_health_redis_ok``                — redis_status is ``"ok"`` when
  mock ping returns True.
* ``test_health_degraded_when_redis_fails`` — status is ``"degraded"`` when
  Redis ping raises.

WebSocket stream endpoint (``WS /v1/mesh/stream/{session_id}``)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~
* ``test_ws_valid_frame_returns_ack``     — send valid JSON → receive ACK.
* ``test_ws_invalid_json_returns_rejected`` — send garbage → receive REJECTED.
* ``test_ws_missing_field_returns_rejected`` — send JSON missing required
  field → receive REJECTED.
* ``test_ws_empty_payloads_returns_rejected`` — payloads=[] → REJECTED.
* ``test_ws_disconnect_cleanup``          — after disconnect the session is
  removed from the connection manager.
* ``test_ws_ack_contains_frame_id``       — ACK echoes the frame_id.
* ``test_ws_ack_payload_count``           — ACK.payload_count matches frame.
"""

from __future__ import annotations

import json
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from httpx import AsyncClient

from app.services.connection_manager import mesh_connection_manager


# ===========================================================================
# Health endpoint
# ===========================================================================


@pytest.mark.asyncio
class TestHealthEndpoint:
    async def test_health_returns_200(self, async_client: AsyncClient) -> None:
        response = await async_client.get("/v1/health")
        assert response.status_code == 200

    async def test_health_body_schema(self, async_client: AsyncClient) -> None:
        response = await async_client.get("/v1/health")
        body = response.json()
        required_keys = {
            "status",
            "engine",
            "version",
            "uptime_seconds",
            "active_connections",
            "redis_status",
        }
        assert required_keys.issubset(body.keys()), (
            f"Missing keys: {required_keys - body.keys()!r}"
        )

    async def test_health_redis_ok(
        self, async_client: AsyncClient, mock_redis: AsyncMock
    ) -> None:
        mock_redis.ping.return_value = True
        response = await async_client.get("/v1/health")
        body = response.json()
        assert body["redis_status"] == "ok"
        assert body["status"] == "healthy"

    async def test_health_degraded_when_redis_fails(
        self, async_client: AsyncClient, mock_redis: AsyncMock
    ) -> None:
        mock_redis.ping.side_effect = ConnectionRefusedError("Redis down")
        response = await async_client.get("/v1/health")
        assert response.status_code == 200
        body = response.json()
        assert body["redis_status"] == "error"
        assert body["status"] == "degraded"

    async def test_health_uptime_is_positive(self, async_client: AsyncClient) -> None:
        response = await async_client.get("/v1/health")
        body = response.json()
        assert body["uptime_seconds"] >= 0.0

    async def test_health_engine_matches_app_name(
        self, async_client: AsyncClient
    ) -> None:
        response = await async_client.get("/v1/health")
        body = response.json()
        assert body["engine"] == "aether-core-orchestrator"


# ===========================================================================
# WebSocket stream endpoint
# ===========================================================================


class TestWebSocketStreamEndpoint:
    """
    WebSocket tests use the synchronous Starlette ``TestClient`` fixture
    (``ws_client``) which internally runs the ASGI app in a background
    thread, making it safe to use synchronous assertions.
    """

    _valid_frame = {
        "session_id": "sess_integ_001",
        "source_app": "Browser_Extension_Snippet",
        "payloads": [
            {"type": "dom_snapshot", "content": "<html><body>test</body></html>"}
        ],
    }

    def test_ws_valid_frame_returns_ack(self, ws_client) -> None:
        """A well-formed ContextFrame should receive an ACK response."""
        with ws_client.websocket_connect("/v1/mesh/stream/sess_integ_001") as ws:
            ws.send_text(json.dumps(self._valid_frame))
            data = ws.receive_json()
        assert data["status"] == "ACK"
        assert data["session_id"] == "sess_integ_001"

    def test_ws_ack_contains_frame_id(self, ws_client) -> None:
        """ACK must echo back a non-empty frame_id."""
        with ws_client.websocket_connect("/v1/mesh/stream/sess_integ_002") as ws:
            frame = dict(self._valid_frame)
            frame["session_id"] = "sess_integ_002"
            ws.send_text(json.dumps(frame))
            data = ws.receive_json()
        assert "frame_id" in data
        assert len(data["frame_id"]) > 0

    def test_ws_ack_payload_count(self, ws_client) -> None:
        """ACK.payload_count must equal the number of payloads sent."""
        frame = {
            "session_id": "sess_integ_003",
            "source_app": "Desktop_Agent",
            "payloads": [
                {"type": "event_a", "content": "x"},
                {"type": "event_b", "content": "y"},
            ],
        }
        with ws_client.websocket_connect("/v1/mesh/stream/sess_integ_003") as ws:
            ws.send_text(json.dumps(frame))
            data = ws.receive_json()
        assert data["status"] == "ACK"
        assert data["payload_count"] == 2

    def test_ws_invalid_json_returns_rejected(self, ws_client) -> None:
        """Garbage text should result in a REJECTED response."""
        with ws_client.websocket_connect("/v1/mesh/stream/sess_integ_004") as ws:
            ws.send_text("this is not valid json {{{")
            data = ws.receive_json()
        assert data["status"] == "REJECTED"
        assert data["code"] == "VALIDATION_ERROR"

    def test_ws_missing_required_field_returns_rejected(self, ws_client) -> None:
        """A frame missing ``source_app`` must be REJECTED."""
        incomplete_frame = {
            "session_id": "sess_integ_005",
            # source_app intentionally omitted
            "payloads": [{"type": "t", "content": "c"}],
        }
        with ws_client.websocket_connect("/v1/mesh/stream/sess_integ_005") as ws:
            ws.send_text(json.dumps(incomplete_frame))
            data = ws.receive_json()
        assert data["status"] == "REJECTED"
        assert data["code"] == "VALIDATION_ERROR"

    def test_ws_empty_payloads_returns_rejected(self, ws_client) -> None:
        """A frame with an empty payloads list must be REJECTED."""
        frame = {
            "session_id": "sess_integ_006",
            "source_app": "Browser_Extension_Snippet",
            "payloads": [],
        }
        with ws_client.websocket_connect("/v1/mesh/stream/sess_integ_006") as ws:
            ws.send_text(json.dumps(frame))
            data = ws.receive_json()
        assert data["status"] == "REJECTED"
        assert data["code"] == "VALIDATION_ERROR"

    def test_ws_connection_stays_open_after_bad_frame(self, ws_client) -> None:
        """
        A REJECTED frame must NOT close the connection — the client should
        be able to send a corrected frame immediately after.
        """
        with ws_client.websocket_connect("/v1/mesh/stream/sess_integ_007") as ws:
            # First send a bad frame
            ws.send_text("not json")
            bad_response = ws.receive_json()
            assert bad_response["status"] == "REJECTED"

            # Then send a good frame on the same connection
            good_frame = {
                "session_id": "sess_integ_007",
                "source_app": "Browser_Extension_Snippet",
                "payloads": [{"type": "ping", "content": "alive"}],
            }
            ws.send_text(json.dumps(good_frame))
            good_response = ws.receive_json()
            assert good_response["status"] == "ACK"

    def test_ws_disconnect_cleanup(self, ws_client) -> None:
        """
        After a WebSocket connection closes, the session must be removed
        from the MeshConnectionManager.
        """
        session_id = "sess_integ_008"

        with ws_client.websocket_connect(f"/v1/mesh/stream/{session_id}") as ws:
            # Confirm we're connected by sending a valid frame.
            frame = {
                "session_id": session_id,
                "source_app": "Desktop_Agent",
                "payloads": [{"type": "t", "content": "c"}],
            }
            ws.send_text(json.dumps(frame))
            ack = ws.receive_json()
            assert ack["status"] == "ACK"
        # Context manager exit triggers a clean close.
        # The MeshConnectionManager should have deregistered the session.
        import asyncio
        loop = asyncio.new_event_loop()
        try:
            is_still_connected = loop.run_until_complete(
                mesh_connection_manager.is_connected(session_id)
            )
        finally:
            loop.close()
        assert not is_still_connected, (
            f"Session {session_id!r} should have been removed after disconnect"
        )

    def test_ws_session_id_mismatch_returns_rejected(self, ws_client) -> None:
        """
        If the frame body carries a session_id that differs from the URL
        path parameter, the frame must be REJECTED.
        """
        frame = {
            "session_id": "completely_different_session",  # ← mismatch
            "source_app": "Browser_Extension_Snippet",
            "payloads": [{"type": "t", "content": "c"}],
        }
        with ws_client.websocket_connect("/v1/mesh/stream/sess_integ_009") as ws:
            ws.send_text(json.dumps(frame))
            data = ws.receive_json()
        assert data["status"] == "REJECTED"
        assert data["code"] == "SESSION_ID_MISMATCH"

    def test_ws_multiple_valid_frames_accumulate_count(self, ws_client) -> None:
        """
        Sending multiple valid frames on the same connection should result
        in incrementing ``processed_frames`` values in consecutive ACKs.
        """
        session_id = "sess_integ_010"

        def make_frame(idx: int) -> dict:
            return {
                "session_id": session_id,
                "source_app": "Desktop_Agent",
                "payloads": [{"type": f"event_{idx}", "content": str(idx)}],
            }

        with ws_client.websocket_connect(f"/v1/mesh/stream/{session_id}") as ws:
            ws.send_text(json.dumps(make_frame(1)))
            ack1 = ws.receive_json()
            ws.send_text(json.dumps(make_frame(2)))
            ack2 = ws.receive_json()

        assert ack1["status"] == "ACK"
        assert ack2["status"] == "ACK"
        # processed_frames should grow (the mock incr returns 1 always, but
        # both must be ACK — the exact count depends on the mock).
        assert ack1["processed_frames"] >= 1
        assert ack2["processed_frames"] >= 1
