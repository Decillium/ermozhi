"""Read-only liveness and readiness probe routes (zero blob writes)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Response, status

from src.gateway.deps import get_dedup_store, get_object_store, get_work_queue
from src.platform.ports import DedupStore, ObjectStore, WorkQueue

router = APIRouter(prefix="/api/v1/health", tags=["Health"])


@router.get("/live", status_code=status.HTTP_200_OK)
async def liveness_probe() -> dict[str, Any]:
    """Liveness probe: zero I/O, verifies process and event loop responsiveness."""
    return {
        "status": "ALIVE",
        "timestamp": datetime.now(UTC).isoformat(),
    }


@router.get("/ready")
async def readiness_probe(
    response: Response,
    object_store: ObjectStore = Depends(get_object_store),  # noqa: B008
    work_queue: WorkQueue = Depends(get_work_queue),  # noqa: B008
    dedup_store: DedupStore = Depends(get_dedup_store),  # noqa: B008
) -> dict[str, Any]:
    """Read-only readiness check pinging Blob, Queue, and Dedup Table in parallel."""
    blob_ok, queue_ok, dedup_ok = await asyncio.gather(
        object_store.ping(),
        work_queue.ping(),
        dedup_store.ping(),
    )
    all_ready = blob_ok and queue_ok and dedup_ok
    if not all_ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "READY" if all_ready else "NOT_READY",
        "components": {
            "object_store": "CONNECTED" if blob_ok else "UNAVAILABLE",
            "work_queue": "CONNECTED" if queue_ok else "UNAVAILABLE",
            "dedup_store": "CONNECTED" if dedup_ok else "UNAVAILABLE",
        },
        "timestamp": datetime.now(UTC).isoformat(),
    }
