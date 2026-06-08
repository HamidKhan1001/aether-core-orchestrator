"""
app/models/context.py
---------------------
Domain models for Project Aether's context-frame protocol.

Every WebSocket message arriving at the mesh stream endpoint is
deserialized into a :class:`ContextFrame`.  After processing, the
orchestrator responds with either an :class:`AckResponse` (success) or an
:class:`ErrorResponse` (validation / processing failure).

All models use Pydantic v2 semantics (``model_config``, ``model_validate``,
etc.).
"""

from __future__ import annotations

import enum
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator


# ---------------------------------------------------------------------------
# Enumerations
# ---------------------------------------------------------------------------


class FrameState(str, enum.Enum):
    """
    Lifecycle state of a :class:`ContextFrame` as it moves through the
    orchestration pipeline.

    Transitions::

        RECEIVED → VALIDATED → PROCESSING → DONE
                             ↘ REJECTED
    """

    RECEIVED = "RECEIVED"
    """Frame has been received over the WebSocket but not yet validated."""

    VALIDATED = "VALIDATED"
    """Frame has passed schema and semantic validation."""

    PROCESSING = "PROCESSING"
    """Frame has been dispatched to the async processing pipeline."""

    DONE = "DONE"
    """Frame has been fully processed and its result persisted to Redis."""

    REJECTED = "REJECTED"
    """Frame failed validation or encountered an unrecoverable processing error."""


# ---------------------------------------------------------------------------
# Sub-models
# ---------------------------------------------------------------------------


class Payload(BaseModel):
    """
    A single semantic unit of data within a :class:`ContextFrame`.

    One frame can carry multiple payloads, each representing a distinct
    event or data artifact emitted by the source application.
    """

    type: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description=(
            "Machine-readable payload type identifier, e.g. "
            "``'dom_snapshot'``, ``'user_action'``, ``'llm_response'``."
        ),
        examples=["dom_snapshot", "user_action"],
    )
    content: str = Field(
        ...,
        min_length=1,
        description="Payload body — typically serialised JSON or plain text.",
    )
    metadata: dict[str, Any] = Field(
        default_factory=dict,
        description=(
            "Arbitrary key-value metadata attached to this payload. "
            "Values must be JSON-serialisable."
        ),
    )

    @field_validator("type", mode="before")
    @classmethod
    def _strip_type(cls, value: str) -> str:
        return value.strip()


# ---------------------------------------------------------------------------
# Core frame model
# ---------------------------------------------------------------------------


class ContextFrame(BaseModel):
    """
    The top-level envelope sent by an Aether mesh client over WebSocket.

    A single :class:`ContextFrame` groups one or more :class:`Payload`
    objects that share the same origination context (session, source app,
    and timestamp).
    """

    session_id: str = Field(
        ...,
        min_length=1,
        max_length=256,
        description=(
            "Unique identifier for the client session.  Injected by the "
            "WebSocket endpoint from the URL path parameter."
        ),
        examples=["sess_01HX3Q9YNFM8GV2DKTA7W0ZBE"],
    )
    source_app: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description=(
            "Identifier of the client application originating this frame, "
            "e.g. ``'Browser_Extension_Snippet'``."
        ),
        examples=["Browser_Extension_Snippet", "Desktop_Agent"],
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(tz=timezone.utc),
        description="ISO-8601 UTC timestamp when the frame was created on the client.",
    )
    payloads: list[Payload] = Field(
        ...,
        min_length=1,
        description="Ordered list of payloads.  Must contain at least one element.",
    )
    frame_id: str = Field(
        default_factory=lambda: str(uuid4()),
        description=(
            "Globally unique frame identifier.  Auto-generated when not "
            "supplied by the client."
        ),
    )

    @model_validator(mode="after")
    def _validate_payload_types_unique_per_frame(self) -> "ContextFrame":
        """
        Warn (but do not reject) frames where the same payload ``type``
        appears more than once.  Duplicate types are valid but unusual —
        this validator is a hook for future policy enforcement.
        """
        seen: set[str] = set()
        duplicates: list[str] = []
        for payload in self.payloads:
            if payload.type in seen:
                duplicates.append(payload.type)
            seen.add(payload.type)
        if duplicates:
            # Attach duplicate info as an attribute for downstream inspection.
            object.__setattr__(self, "_duplicate_payload_types", duplicates)
        return self

    @field_validator("session_id", "source_app", mode="before")
    @classmethod
    def _strip_strings(cls, value: str) -> str:
        return value.strip()


# ---------------------------------------------------------------------------
# Response models
# ---------------------------------------------------------------------------


class AckResponse(BaseModel):
    """
    Successful processing acknowledgement returned to the WebSocket client
    after a :class:`ContextFrame` is fully queued in Redis.
    """

    status: str = Field(
        default="ACK",
        description="Always ``'ACK'`` for successful acknowledgements.",
    )
    session_id: str = Field(
        ...,
        description="Echoed session identifier from the inbound frame.",
    )
    frame_id: str = Field(
        ...,
        description="The unique ID of the frame that was processed.",
    )
    processed_frames: int = Field(
        ...,
        ge=0,
        description="Cumulative number of frames processed for this session.",
    )
    payload_count: int = Field(
        ...,
        ge=0,
        description="Number of payloads contained in the acknowledged frame.",
    )
    state: FrameState = Field(
        default=FrameState.DONE,
        description="Terminal lifecycle state of the acknowledged frame.",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(tz=timezone.utc),
        description="UTC timestamp when the ACK was generated.",
    )


class ErrorResponse(BaseModel):
    """
    Error response returned to the WebSocket client when a frame cannot be
    processed — either due to a validation failure or an internal error.
    """

    status: str = Field(
        default="REJECTED",
        description="Always ``'REJECTED'`` for error responses.",
    )
    code: str = Field(
        ...,
        description=(
            "Machine-readable error code, e.g. ``'VALIDATION_ERROR'``, "
            "``'REDIS_UNAVAILABLE'``, ``'RATE_LIMITED'``."
        ),
        examples=["VALIDATION_ERROR", "REDIS_UNAVAILABLE", "RATE_LIMITED"],
    )
    message: str = Field(
        ...,
        description="Human-readable description of the error.",
    )
    state: FrameState = Field(
        default=FrameState.REJECTED,
        description="Always ``FrameState.REJECTED`` for error responses.",
    )
    timestamp: datetime = Field(
        default_factory=lambda: datetime.now(tz=timezone.utc),
        description="UTC timestamp when the error was generated.",
    )
