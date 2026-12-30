"""Async retention cleanup job honoring `AppSettings.retention_days` (zero print())."""

from __future__ import annotations

import asyncio
import datetime
import logging
import sys

from src.platform.azure_storage import (
    AsyncAzureBlobStore,
    AsyncAzureSessionStore,
    AsyncAzureStatusStore,
    AsyncAzureWorkQueue,
    create_azure_storage_clients,
)
from src.platform.ports import ObjectStore, SessionStore, StatusStore, WorkQueue
from src.platform.telemetry import TelemetryManager
from src.settings import AppSettings, get_settings

logger = logging.getLogger(__name__)


def _parse_blob_date_from_path(blob_path: str) -> datetime.date | None:
    """Parse `YYYY/MM/DD` from paths like `raw/{source}/YYYY/MM/DD/...` or `events/YYYY/MM/DD/`."""
    parts = blob_path.split("/")
    for idx in range(len(parts) - 2):
        y_s, m_s, d_s = parts[idx], parts[idx + 1], parts[idx + 2]
        if len(y_s) == 4 and len(m_s) == 2 and len(d_s) == 2:
            try:
                return datetime.date(int(y_s), int(m_s), int(d_s))
            except ValueError:
                continue
    return None


class CleanupJob:
    """Purges expired sessions, old delivery statuses, old DLQ items, and old raw/quarantine."""

    def __init__(
        self,
        *,
        object_store: ObjectStore,
        work_queue: WorkQueue,
        session_store: SessionStore,
        status_store: StatusStore,
        retention_days: int = 30,
        market_container: str = "market",
    ) -> None:
        self.object_store = object_store
        self.work_queue = work_queue
        self.session_store = session_store
        self.status_store = status_store
        self.retention_days = retention_days
        self.market_container = market_container

    async def run_cleanup(
        self,
        *,
        current_time: datetime.datetime | None = None,
    ) -> dict[str, int]:
        now = current_time or datetime.datetime.now(datetime.UTC)
        cutoff = now - datetime.timedelta(days=self.retention_days)
        cutoff_date = cutoff.date()

        sessions_deleted = await self.session_store.purge_expired(now=now)
        statuses_deleted = await self.status_store.purge_older_than(cutoff=cutoff)
        dlq_deleted = await self.work_queue.purge_expired_dead_letters(cutoff=cutoff)

        raw_deleted = 0
        for prefix in ("raw/", "quarantine/"):
            blobs = await self.object_store.list_prefix(self.market_container, prefix)
            for path in blobs:
                blob_date = _parse_blob_date_from_path(path)
                if (
                    blob_date is not None
                    and blob_date < cutoff_date
                    and await self.object_store.delete(self.market_container, path)
                ):
                    raw_deleted += 1

        stats = {
            "sessions_deleted": sessions_deleted,
            "statuses_deleted": statuses_deleted,
            "dlq_deleted": dlq_deleted,
            "blobs_deleted": raw_deleted,
        }
        logger.info(
            "Retention cleanup complete (retention_days=%d): %s",
            self.retention_days,
            stats,
        )
        return stats


async def _run_cli(settings: AppSettings) -> dict[str, int]:
    clients = create_azure_storage_clients(settings)
    try:
        job = CleanupJob(
            object_store=AsyncAzureBlobStore(
                clients.blob_service,
                containers=(settings.blob_container_market, settings.blob_container_audit),
            ),
            work_queue=AsyncAzureWorkQueue(
                clients.queue_service,
                inbound_queue=settings.queue_inbound,
                dlq_queue=settings.queue_dlq,
            ),
            session_store=AsyncAzureSessionStore(
                clients.table_service,
                table_name=settings.table_sessions,
            ),
            status_store=AsyncAzureStatusStore(
                clients.table_service,
                table_name=settings.table_statuses,
                retention_days=settings.retention_days,
            ),
            retention_days=settings.retention_days,
            market_container=settings.blob_container_market,
        )
        return await job.run_cleanup()
    finally:
        await clients.close()


def main() -> int:
    settings = get_settings()
    TelemetryManager.configure_logging(
        settings.log_level,
        json_logs=(settings.app_env == "production"),
    )
    try:
        asyncio.run(_run_cli(settings))
        return 0
    except Exception:
        logger.exception("Cleanup job failed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
