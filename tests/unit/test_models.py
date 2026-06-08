"""
tests/unit/test_models.py
--------------------------
Unit tests for Pydantic domain models in :mod:`app.models.context`.

Coverage
--------
* :class:`~app.models.context.Payload` — field validation, defaults.
* :class:`~app.models.context.ContextFrame` — valid construction, missing
  required fields, empty payload list, timestamp defaults.
* :class:`~app.models.context.AckResponse` — field presence and defaults.
* :class:`~app.models.context.ErrorResponse` — field presence and defaults.
* :class:`~app.models.context.FrameState` — enumeration values.
"""

from __future__ import annotations

from datetime import datetime, timezone
from uuid import UUID

import pytest
from pydantic import ValidationError

from app.models.context import (
    AckResponse,
    ContextFrame,
    ErrorResponse,
    FrameState,
    Payload,
)


# ===========================================================================
# FrameState
# ===========================================================================


class TestFrameState:
    def test_all_values_are_strings(self) -> None:
        """FrameState extends str so values can be JSON-serialised directly."""
        for member in FrameState:
            assert isinstance(member.value, str)

    def test_expected_members_exist(self) -> None:
        expected = {"RECEIVED", "VALIDATED", "PROCESSING", "DONE", "REJECTED"}
        actual = {m.value for m in FrameState}
        assert actual == expected

    def test_lookup_by_value(self) -> None:
        assert FrameState("DONE") is FrameState.DONE

    def test_invalid_value_raises(self) -> None:
        with pytest.raises(ValueError):
            FrameState("UNKNOWN")


# ===========================================================================
# Payload
# ===========================================================================


class TestPayload:
    def test_valid_minimal_payload(self) -> None:
        p = Payload(type="dom_snapshot", content="<html/>")
        assert p.type == "dom_snapshot"
        assert p.content == "<html/>"
        assert p.metadata == {}

    def test_metadata_accepts_nested_values(self) -> None:
        p = Payload(
            type="user_action",
            content="click",
            metadata={"source": "button", "extra": {"nested": True}},
        )
        assert p.metadata["extra"]["nested"] is True

    def test_type_is_stripped(self) -> None:
        p = Payload(type="  dom_snapshot  ", content="x")
        assert p.type == "dom_snapshot"

    def test_empty_type_raises(self) -> None:
        with pytest.raises(ValidationError) as exc_info:
            Payload(type="", content="x")
        errors = exc_info.value.errors(include_url=False)
        assert any(e["loc"] == ("type",) for e in errors)

    def test_empty_content_raises(self) -> None:
        with pytest.raises(ValidationError) as exc_info:
            Payload(type="t", content="")
        errors = exc_info.value.errors(include_url=False)
        assert any(e["loc"] == ("content",) for e in errors)

    def test_missing_type_raises(self) -> None:
        with pytest.raises(ValidationError):
            Payload(content="x")  # type: ignore[call-arg]

    def test_missing_content_raises(self) -> None:
        with pytest.raises(ValidationError):
            Payload(type="t")  # type: ignore[call-arg]

    def test_type_max_length(self) -> None:
        with pytest.raises(ValidationError):
            Payload(type="x" * 129, content="y")

    def test_model_dump_roundtrip(self) -> None:
        original = Payload(type="event", content="{}", metadata={"k": "v"})
        restored = Payload.model_validate(original.model_dump())
        assert restored == original


# ===========================================================================
# ContextFrame
# ===========================================================================


class TestContextFrame:
    _valid_payload = {"type": "dom_snapshot", "content": "<html/>"}

    def _make_frame(self, **overrides) -> dict:
        base = {
            "session_id": "sess_abc123",
            "source_app": "Browser_Extension_Snippet",
            "payloads": [self._valid_payload],
        }
        base.update(overrides)
        return base

    # -- Valid construction --------------------------------------------------

    def test_valid_minimal_frame(self) -> None:
        frame = ContextFrame(**self._make_frame())
        assert frame.session_id == "sess_abc123"
        assert frame.source_app == "Browser_Extension_Snippet"
        assert len(frame.payloads) == 1
        assert isinstance(frame.timestamp, datetime)

    def test_frame_id_is_uuid(self) -> None:
        frame = ContextFrame(**self._make_frame())
        # Should not raise
        UUID(frame.frame_id)

    def test_timestamp_defaults_to_utc(self) -> None:
        frame = ContextFrame(**self._make_frame())
        assert frame.timestamp.tzinfo is not None

    def test_custom_timestamp_accepted(self) -> None:
        ts = datetime(2025, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
        frame = ContextFrame(**self._make_frame(timestamp=ts))
        assert frame.timestamp == ts

    def test_multiple_payloads(self) -> None:
        payloads = [
            {"type": "dom_snapshot", "content": "<html/>"},
            {"type": "user_action", "content": "click"},
        ]
        frame = ContextFrame(**self._make_frame(payloads=payloads))
        assert len(frame.payloads) == 2

    def test_session_id_and_source_app_stripped(self) -> None:
        frame = ContextFrame(**self._make_frame(
            session_id="  sess_123  ",
            source_app="  MyApp  ",
        ))
        assert frame.session_id == "sess_123"
        assert frame.source_app == "MyApp"

    # -- Missing required fields ---------------------------------------------

    def test_missing_session_id_raises(self) -> None:
        data = self._make_frame()
        del data["session_id"]
        with pytest.raises(ValidationError) as exc_info:
            ContextFrame(**data)
        errors = exc_info.value.errors(include_url=False)
        assert any(e["loc"] == ("session_id",) for e in errors)

    def test_missing_source_app_raises(self) -> None:
        data = self._make_frame()
        del data["source_app"]
        with pytest.raises(ValidationError) as exc_info:
            ContextFrame(**data)
        errors = exc_info.value.errors(include_url=False)
        assert any(e["loc"] == ("source_app",) for e in errors)

    def test_missing_payloads_raises(self) -> None:
        data = self._make_frame()
        del data["payloads"]
        with pytest.raises(ValidationError) as exc_info:
            ContextFrame(**data)
        errors = exc_info.value.errors(include_url=False)
        assert any(e["loc"] == ("payloads",) for e in errors)

    # -- Empty payloads list -------------------------------------------------

    def test_empty_payloads_raises(self) -> None:
        """ContextFrame requires at least one payload (min_length=1)."""
        with pytest.raises(ValidationError) as exc_info:
            ContextFrame(**self._make_frame(payloads=[]))
        errors = exc_info.value.errors(include_url=False)
        assert any(e["loc"] == ("payloads",) for e in errors)

    # -- model_dump / model_validate roundtrip --------------------------------

    def test_model_dump_roundtrip(self) -> None:
        original = ContextFrame(**self._make_frame())
        dumped = original.model_dump()
        restored = ContextFrame.model_validate(dumped)
        assert restored.session_id == original.session_id
        assert restored.frame_id == original.frame_id
        assert len(restored.payloads) == len(original.payloads)

    def test_model_dump_json(self) -> None:
        """model_dump_json() must produce valid JSON without raising."""
        frame = ContextFrame(**self._make_frame())
        json_str = frame.model_dump_json()
        import json
        parsed = json.loads(json_str)
        assert parsed["session_id"] == "sess_abc123"

    # -- model_copy ----------------------------------------------------------

    def test_model_copy_update_session_id(self) -> None:
        frame = ContextFrame(**self._make_frame())
        updated = frame.model_copy(update={"session_id": "new_sess"})
        assert updated.session_id == "new_sess"
        assert updated.source_app == frame.source_app


# ===========================================================================
# AckResponse
# ===========================================================================


class TestAckResponse:
    def test_valid_ack_response(self) -> None:
        ack = AckResponse(
            session_id="sess_001",
            frame_id="frame_xyz",
            processed_frames=5,
            payload_count=2,
        )
        assert ack.status == "ACK"
        assert ack.session_id == "sess_001"
        assert ack.frame_id == "frame_xyz"
        assert ack.processed_frames == 5
        assert ack.payload_count == 2
        assert ack.state == FrameState.DONE

    def test_timestamp_defaults_to_utc(self) -> None:
        ack = AckResponse(
            session_id="s",
            frame_id="f",
            processed_frames=1,
            payload_count=1,
        )
        assert ack.timestamp.tzinfo is not None

    def test_status_is_always_ack(self) -> None:
        ack = AckResponse(
            session_id="s",
            frame_id="f",
            processed_frames=0,
            payload_count=0,
        )
        assert ack.status == "ACK"

    def test_negative_processed_frames_raises(self) -> None:
        with pytest.raises(ValidationError):
            AckResponse(
                session_id="s",
                frame_id="f",
                processed_frames=-1,
                payload_count=0,
            )

    def test_model_dump_contains_expected_keys(self) -> None:
        ack = AckResponse(
            session_id="s",
            frame_id="f",
            processed_frames=3,
            payload_count=1,
        )
        d = ack.model_dump()
        expected_keys = {
            "status", "session_id", "frame_id",
            "processed_frames", "payload_count", "state", "timestamp",
        }
        assert expected_keys.issubset(d.keys())


# ===========================================================================
# ErrorResponse
# ===========================================================================


class TestErrorResponse:
    def test_valid_error_response(self) -> None:
        err = ErrorResponse(
            code="VALIDATION_ERROR",
            message="Frame missing required field 'session_id'.",
        )
        assert err.status == "REJECTED"
        assert err.code == "VALIDATION_ERROR"
        assert err.state == FrameState.REJECTED

    def test_timestamp_defaults_to_utc(self) -> None:
        err = ErrorResponse(code="E", message="msg")
        assert err.timestamp.tzinfo is not None

    def test_status_is_always_rejected(self) -> None:
        err = ErrorResponse(code="E", message="m")
        assert err.status == "REJECTED"

    def test_missing_code_raises(self) -> None:
        with pytest.raises(ValidationError):
            ErrorResponse(message="m")  # type: ignore[call-arg]

    def test_missing_message_raises(self) -> None:
        with pytest.raises(ValidationError):
            ErrorResponse(code="E")  # type: ignore[call-arg]

    def test_model_dump_contains_expected_keys(self) -> None:
        err = ErrorResponse(code="REDIS_UNAVAILABLE", message="Cannot reach Redis.")
        d = err.model_dump()
        expected_keys = {"status", "code", "message", "state", "timestamp"}
        assert expected_keys.issubset(d.keys())

    def test_different_error_codes(self) -> None:
        for code in ("VALIDATION_ERROR", "REDIS_UNAVAILABLE", "RATE_LIMITED", "SESSION_ID_MISMATCH"):
            err = ErrorResponse(code=code, message="test")
            assert err.code == code
