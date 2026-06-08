"""
app/core/config.py
------------------
Centralised application configuration via Pydantic BaseSettings.
All values are read from environment variables or an optional .env file.
The get_settings() singleton is cached via functools.lru_cache so the
environment is only parsed once per process lifetime.
"""

from __future__ import annotations

import os
from functools import lru_cache
from typing import List

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """
    Project Aether — Core Orchestrator runtime settings.

    All fields map 1-to-1 to an environment variable of the same name
    (case-insensitive).  Override at runtime via environment or .env file.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # ------------------------------------------------------------------ #
    # Application identity                                                 #
    # ------------------------------------------------------------------ #
    APP_NAME: str = Field(
        default="aether-core-orchestrator",
        description="Human-readable service name surfaced in health checks and logs.",
    )
    VERSION: str = Field(
        default="1.0.0",
        description="Semantic version of this service.",
    )
    DEBUG: bool = Field(
        default=False,
        description="Enable debug mode.  MUST be False in production.",
    )

    # ------------------------------------------------------------------ #
    # Redis                                                                #
    # ------------------------------------------------------------------ #
    REDIS_URL: str = Field(
        default="redis://localhost:6379",
        description="Redis connection URL (scheme://host:port).",
    )
    REDIS_PASSWORD: str | None = Field(
        default=None,
        description="Optional Redis AUTH password.",
    )
    REDIS_DB: int = Field(
        default=0,
        ge=0,
        le=15,
        description="Redis logical database index (0–15).",
    )

    # ------------------------------------------------------------------ #
    # Connection & rate limiting                                           #
    # ------------------------------------------------------------------ #
    MAX_CONNECTIONS: int = Field(
        default=1000,
        ge=1,
        description="Maximum concurrent WebSocket sessions.",
    )
    RATE_LIMIT_RPS: float = Field(
        default=100.0,
        gt=0,
        description="Per-session frame-processing rate limit (requests per second).",
    )

    # ------------------------------------------------------------------ #
    # Observability                                                        #
    # ------------------------------------------------------------------ #
    LOG_LEVEL: str = Field(
        default="INFO",
        description="Logging verbosity: DEBUG | INFO | WARNING | ERROR | CRITICAL.",
    )

    # ------------------------------------------------------------------ #
    # CORS                                                                 #
    # ------------------------------------------------------------------ #
    CORS_ORIGINS: List[str] = Field(
        default=["*"],
        description=(
            "List of allowed CORS origins.  In production replace '*' with "
            "an explicit allow-list."
        ),
    )

    # ------------------------------------------------------------------ #
    # Frame lifecycle                                                      #
    # ------------------------------------------------------------------ #
    FRAME_TTL_SECONDS: int = Field(
        default=3600,
        ge=1,
        description="Redis key TTL for stored ContextFrame data (seconds).",
    )

    # ------------------------------------------------------------------ #
    # Validators                                                           #
    # ------------------------------------------------------------------ #
    @field_validator("LOG_LEVEL", mode="before")
    @classmethod
    def _normalise_log_level(cls, value: str) -> str:
        normalised = value.upper()
        allowed = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if normalised not in allowed:
            raise ValueError(
                f"LOG_LEVEL must be one of {allowed!r}, got {value!r}."
            )
        return normalised

    @field_validator("CORS_ORIGINS", mode="before")
    @classmethod
    def _parse_cors_origins(cls, value: object) -> List[str]:
        """Accept either a list or a comma-separated string."""
        if isinstance(value, str):
            return [origin.strip() for origin in value.split(",") if origin.strip()]
        return value  # type: ignore[return-value]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """
    Return the application settings singleton.

    Results are cached after the first call.  In test suites, call
    ``get_settings.cache_clear()`` between tests that mutate environment
    variables to avoid cross-test pollution.
    """
    return Settings()
