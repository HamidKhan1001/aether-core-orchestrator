"""
app/services/frame_processor.py
---------------------------------
Async frame validation and processing pipeline for the Aether mesh.

:class:`FrameProcessor` is the single point responsible for:

1. **Validation** — deserialising raw JSON into a :class:`ContextFrame` and
   enforcing any domain invariants.
2. **State tracking** — advancing the frame through the
   :class:`~app.models.context.FrameState` lifecycle via Redis.
3. **Persistence** — pushing the validated frame payload into a
   per-session Redis list for downstream worker consumption.
4. **TTL enforcement** — resetting the per-session key TTL on every write.

All I/O is fully async and uses ``redis.asyncio``.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import redis.asyncio as aioredis
from pydantic import ValidationError

from app.core.config import get_settings
from app.core.logging import get_logger
from app.models.context import (
    AckResponse,
    ContextFrame,
    ErrorResponse,
    FrameState,
)

log = get_logger(__name__)

# Redis key prefixes --------------------------------------------------------
_KEY_FRAMES = "aether:frames:{session_id}"
_KEY_STATE = "aether:state:{session_id}:{frame_id}"
_KEY_COUNT = "aether:count:{session_id}"


class FrameProcessor:
    """
    Stateless async service for validating and processing
    :class:`~app.models.context.ContextFrame` objects.

    An instance requires an active ``redis.asyncio.Redis`` client, which
    is injected at construction time (or supplied per-call via the
    ``redis_client`` parameter on individual methods for testability).

    Parameters
    ----------
    redis_client:
        An open ``redis.asyncio.Redis`` connection used for persistence.
    """

    def __init__(self, redis_client: aioredis.Redis) -> None:
        self._redis: aioredis.Redis = redis_client
        self._settings = get_settings()

    # ------------------------------------------------------------------
    # Validation
    # ------------------------------------------------------------------

    def validate_frame(self, raw_json: str) -> ContextFrame | None:
        """
        Deserialise and validate a raw JSON string into a
        :class:`ContextFrame`.

        Parameters
        ----------
        raw_json:
            UTF-8 JSON string received from the WebSocket client.

        Returns
        -------
        ContextFrame | None
            A valid :class:`ContextFrame` on success, or ``None`` when the
            input is malformed JSON or fails Pydantic validation.  Error
            details are emitted as structured log entries so the caller does
            not need to re-parse them.
        """
        try:
            data: dict[str, Any] = json.loads(raw_json)
        except json.JSONDecodeError as exc:
            log.warning(
                "frame_json_decode_error",
                error=str(exc),
                raw_preview=raw_json[:200],
            )
            return None

        try:
            frame = ContextFrame.model_validate(data)
        except ValidationError as exc:
            log.warning(
                "frame_validation_error",
                error_count=exc.error_count(),
                errors=exc.errors(include_url=False),
            )
            return None

        log.debug(
            "frame_validated",
            frame_id=frame.frame_id,
            session_id=frame.session_id,
            payload_count=len(frame.payloads),
        )
        return frame

    # ------------------------------------------------------------------
    # Processing
    # ------------------------------------------------------------------

    async def process_frame(
        self,
        session_id: str,
        frame: ContextFrame,
    ) -> AckResponse:
        """
        Persist a validated :class:`ContextFrame` to Redis and return an
        :class:`AckResponse`.

        The operation is broken into atomic Redis pipelined commands to
        minimise round-trips:

        1. ``LPUSH`` the serialised frame onto the per-session list.
        2. ``EXPIRE`` the list to enforce ``FRAME_TTL_SECONDS``.
        3. ``INCR`` the per-session frame counter.
        4. ``SET`` the per-frame state key to ``DONE`` with the same TTL.

        Parameters
        ----------
        session_id:
            The session the frame belongs to (injected from the URL path).
        frame:
            A :class:`ContextFrame` that has already passed validation.

        Returns
        -------
        AckResponse
            Acknowledgement carrying the cumulative frame count and metadata.

        Raises
        ------
        RuntimeError
            If the Redis pipeline fails in a way that cannot be recovered
            (the caller should translate this into an
            :class:`ErrorResponse`).
        """
        frames_key = _KEY_FRAMES.format(session_id=session_id)
        state_key = _KEY_STATE.format(
            session_id=session_id, frame_id=frame.frame_id
        )
        count_key = _KEY_COUNT.format(session_id=session_id)
        ttl = self._settings.FRAME_TTL_SECONDS

        # Mark the frame as PROCESSING before hitting Redis.
        await self._set_frame_state(state_key, FrameState.PROCESSING, ttl)

        try:
            async with self._redis.pipeline(transaction=True) as pipe:
                pipe.lpush(frames_key, frame.model_dump_json())
                pipe.expire(frames_key, ttl)
                pipe.incr(count_key)
                pipe.expire(count_key, ttl)
                pipe.set(state_key, FrameState.DONE.value, ex=ttl)
                results = await pipe.execute()

            # INCR result is at index 2 (0-based).
            total_frames: int = int(results[2])

        except aioredis.RedisError as exc:
            log.error(
                "redis_pipeline_error",
                frame_id=frame.frame_id,
                session_id=session_id,
                error=str(exc),
                exc_info=True,
            )
            raise RuntimeError(f"Redis pipeline failure: {exc}") from exc

        log.info(
            "frame_processed",
            frame_id=frame.frame_id,
            session_id=session_id,
            payload_count=len(frame.payloads),
            total_session_frames=total_frames,
        )

        return AckResponse(
            session_id=session_id,
            frame_id=frame.frame_id,
            processed_frames=total_frames,
            payload_count=len(frame.payloads),
            state=FrameState.DONE,
            timestamp=datetime.now(tz=timezone.utc),
        )

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    async def get_session_frame_count(self, session_id: str) -> int:
        """
        Return the number of frames processed for *session_id*.

        Reads the Redis counter key directly.  Returns ``0`` if the session
        has no recorded activity.

        Parameters
        ----------
        session_id:
            Target session identifier.
        """
        count_key = _KEY_COUNT.format(session_id=session_id)
        try:
            value: bytes | None = await self._redis.get(count_key)
            return int(value) if value is not None else 0
        except aioredis.RedisError as exc:
            log.warning(
                "redis_get_count_error",
                session_id=session_id,
                error=str(exc),
            )
            return 0

    async def get_frame_state(self, session_id: str, frame_id: str) -> FrameState | None:
        """
        Retrieve the current lifecycle state of a specific frame from Redis.

        Parameters
        ----------
        session_id:
            The owning session.
        frame_id:
            The unique frame identifier.

        Returns
        -------
        FrameState | None
            The current :class:`FrameState`, or ``None`` if the key has
            expired or the frame was never recorded.
        """
        state_key = _KEY_STATE.format(session_id=session_id, frame_id=frame_id)
        try:
            raw: bytes | None = await self._redis.get(state_key)
            if raw is None:
                return None
            return FrameState(raw.decode() if isinstance(raw, bytes) else raw)
        except (aioredis.RedisError, ValueError) as exc:
            log.warning(
                "redis_get_state_error",
                session_id=session_id,
                frame_id=frame_id,
                error=str(exc),
            )
            return None

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    async def _set_frame_state(
        self, state_key: str, state: FrameState, ttl: int
    ) -> None:
        """Persist a frame state value to Redis, swallowing non-fatal errors."""
        try:
            await self._redis.set(state_key, state.value, ex=ttl)
        except aioredis.RedisError as exc:
            # State tracking is best-effort; don't abort the main pipeline.
            log.warning(
                "redis_set_state_error",
                state_key=state_key,
                state=state.value,
                error=str(exc),
            )


def build_error_response(
    code: str,
    message: str,
) -> ErrorResponse:
    """
    Convenience factory for :class:`ErrorResponse` objects.

    Parameters
    ----------
    code:
        Machine-readable error code (e.g. ``"VALIDATION_ERROR"``).
    message:
        Human-readable description.
    """
    return ErrorResponse(
        code=code,
        message=message,
        state=FrameState.REJECTED,
        timestamp=datetime.now(tz=timezone.utc),
    )
