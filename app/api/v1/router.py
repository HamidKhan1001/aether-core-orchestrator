"""
app/api/v1/router.py
---------------------
API v1 router — aggregates all versioned endpoints into a single
:class:`~fastapi.APIRouter` that is mounted at ``/v1`` by the application
factory in :mod:`app.main`.

Adding new endpoint modules
----------------------------
1. Create ``app/api/v1/endpoints/<module>.py``.
2. Import its ``router`` here and call ``v1_router.include_router(...)``.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.v1.endpoints.health import router as health_router
from app.api.v1.endpoints.stream import router as stream_router

v1_router = APIRouter()

# -- Health ------------------------------------------------------------------
v1_router.include_router(
    health_router,
    tags=["Operations"],
)

# -- WebSocket mesh stream ---------------------------------------------------
v1_router.include_router(
    stream_router,
    tags=["Mesh Stream"],
)
