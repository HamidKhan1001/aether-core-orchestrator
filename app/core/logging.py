"""
app/core/logging.py
-------------------
Structured, JSON-capable logging configuration for the Aether Core
Orchestrator.

In production (DEBUG=False) every log record is emitted as a single JSON
line, making it trivially ingestible by log aggregators such as Loki,
Datadog, or Cloud Logging.

In development (DEBUG=True) records are rendered in a human-friendly
key=value format via structlog's ConsoleRenderer.

Usage::

    from app.core.logging import get_logger

    log = get_logger(__name__)
    log.info("frame_received", session_id=sid, payload_count=3)
"""

from __future__ import annotations

import logging
import sys
from typing import Any

import structlog
from structlog.types import EventDict, WrappedLogger


# ---------------------------------------------------------------------------
# Custom processors
# ---------------------------------------------------------------------------

def _add_app_context(
    logger: WrappedLogger,  # noqa: ARG001
    method: str,            # noqa: ARG001
    event_dict: EventDict,
) -> EventDict:
    """Inject a stable ``service`` key into every log record."""
    # Imported lazily to avoid a circular dependency at module load time.
    from app.core.config import get_settings  # noqa: PLC0415

    settings = get_settings()
    event_dict.setdefault("service", settings.APP_NAME)
    event_dict.setdefault("version", settings.VERSION)
    return event_dict


def _drop_color_message_key(
    logger: WrappedLogger,  # noqa: ARG001
    method: str,            # noqa: ARG001
    event_dict: EventDict,
) -> EventDict:
    """
    Remove the ``color_message`` key that uvicorn injects when it detects a
    TTY so that it does not pollute JSON output.
    """
    event_dict.pop("color_message", None)
    return event_dict


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def configure_logging(level: str = "INFO", *, force_json: bool = False) -> None:
    """
    Configure the root stdlib logger and structlog pipeline.

    Parameters
    ----------
    level:
        Logging level string as accepted by :pymod:`logging`
        (``"DEBUG"``, ``"INFO"``, ``"WARNING"``, ``"ERROR"``, ``"CRITICAL"``).
    force_json:
        When *True* always use the JSON renderer regardless of the *DEBUG*
        flag.  Useful when running behind a log-collector that expects JSON
        even during local development.
    """
    from app.core.config import get_settings  # noqa: PLC0415

    settings = get_settings()
    log_level = getattr(logging, level.upper(), logging.INFO)
    use_json: bool = force_json or not settings.DEBUG

    # ------------------------------------------------------------------ #
    # stdlib root logger — capture everything from third-party libraries  #
    # ------------------------------------------------------------------ #
    logging.basicConfig(
        format="%(message)s",
        stream=sys.stdout,
        level=log_level,
        force=True,
    )

    # Silence noisy third-party loggers in production.
    if not settings.DEBUG:
        logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
        logging.getLogger("uvicorn.error").setLevel(logging.WARNING)

    # ------------------------------------------------------------------ #
    # Shared processors applied to both structlog-native and stdlib records#
    # ------------------------------------------------------------------ #
    shared_processors: list[Any] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _add_app_context,
        _drop_color_message_key,
        structlog.processors.StackInfoRenderer(),
        structlog.processors.ExceptionRenderer(),
    ]

    if use_json:
        renderer: Any = structlog.processors.JSONRenderer()
    else:
        renderer = structlog.dev.ConsoleRenderer(colors=True)

    # ------------------------------------------------------------------ #
    # structlog configuration                                              #
    # ------------------------------------------------------------------ #
    structlog.configure(
        processors=shared_processors
        + [
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    # ------------------------------------------------------------------ #
    # Attach a ProcessorFormatter to the root handler so that stdlib       #
    # records also flow through the structlog pipeline.                   #
    # ------------------------------------------------------------------ #
    formatter = structlog.stdlib.ProcessorFormatter(
        processor=renderer,
        foreign_pre_chain=shared_processors,
    )
    root_handler = logging.StreamHandler(sys.stdout)
    root_handler.setFormatter(formatter)

    root_logger = logging.getLogger()
    # Remove any handlers added by basicConfig before attaching ours.
    root_logger.handlers.clear()
    root_logger.addHandler(root_handler)
    root_logger.setLevel(log_level)


def get_logger(name: str | None = None) -> structlog.stdlib.BoundLogger:
    """
    Return a structlog bound logger.

    Parameters
    ----------
    name:
        Logger name — typically ``__name__`` of the calling module.
    """
    return structlog.get_logger(name)
