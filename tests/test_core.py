import pytest
from fastapi.testclient import TestClient
from unittest.mock import AsyncMock, patch
from app.main import app

client = TestClient(app)


def test_health_check():
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "healthy", "engine": "Aether Core"}


def test_websocket_invalid_payload():
    with client.websocket_connect("/v1/mesh/stream/test-session-123") as ws:
        ws.send_text('{"bad_key": "malformed_data"}')
        data = ws.receive_json()
        assert data["status"] == "REJECTED"


def test_websocket_valid_payload():
    payload = {
        "source_app": "test_client",
        "payloads": [{"type": "keystroke", "content": "hello"}],
    }
    with client.websocket_connect("/v1/mesh/stream/test-session-456") as ws:
        ws.send_text(__import__("json").dumps(payload))
        data = ws.receive_json()
        assert data["status"] == "ACK"
        assert data["processed_frames"] == 1
