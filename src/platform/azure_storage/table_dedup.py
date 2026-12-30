"""Atomic Azure Table Storage webhook deduplication adapter (`InboundDedup`)."""

from __future__ import annotations

import contextlib
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceNotFoundError,
)
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient, TableServiceClient

from src.contracts.v1 import ProcessingStatus
from src.platform.azure_storage.paths import validate_table_key
from src.platform.ports import StorageError

logger = logging.getLogger(__name__)


class AsyncAzureDedupStore:
    """ETag-atomic webhook deduplication using Table Storage `create_entity()`."""

    def __init__(
        self,
        service_client: TableServiceClient,
        *,
        table_name: str = "InboundDedup",
        retention_days: int = 30,
    ) -> None:
        self._service = service_client
        self._table_name = table_name
        self._retention_days = retention_days
        self._table: TableClient = service_client.get_table_client(table_name)

    async def ensure_table(self) -> None:
        """Idempotently create the deduplication table."""
        with contextlib.suppress(ResourceExistsError):
            await self._table.create_table()

    async def try_claim(
        self,
        provider: str,
        provider_message_id: str,
        *,
        message_id: str,
        event_id: str,
        participant_ref: str,
        received_at: str,
    ) -> tuple[bool, dict[str, Any] | None]:
        """Atomically claim `(provider, provider_message_id)` with zero check-then-act race."""
        pk = validate_table_key(provider.strip().lower(), field_name="provider")
        rk = validate_table_key(provider_message_id.strip(), field_name="provider_message_id")
        expires_at = (datetime.now(UTC) + timedelta(days=self._retention_days)).isoformat()

        entity: dict[str, Any] = {
            "PartitionKey": pk,
            "RowKey": rk,
            "message_id": message_id,
            "event_id": event_id,
            "participant_ref": participant_ref,
            "status": ProcessingStatus.ACCEPTED.value,
            "received_at": received_at,
            "expires_at": expires_at,
        }

        try:
            await self._table.create_entity(entity=entity)
            return True, None
        except ResourceExistsError:
            try:
                existing = await self._table.get_entity(partition_key=pk, row_key=rk)
                return False, dict(existing)
            except ResourceNotFoundError:
                return False, None
        except HttpResponseError as exc:
            raise StorageError(f"Dedup claim failed in table '{self._table_name}'") from exc

    async def mark_status(
        self,
        provider: str,
        provider_message_id: str,
        status: ProcessingStatus,
    ) -> None:
        pk = validate_table_key(provider.strip().lower(), field_name="provider")
        rk = validate_table_key(provider_message_id.strip(), field_name="provider_message_id")
        try:
            await self._table.update_entity(
                mode=UpdateMode.MERGE,
                entity={
                    "PartitionKey": pk,
                    "RowKey": rk,
                    "status": status.value,
                    "updated_at": datetime.now(UTC).isoformat(),
                },
            )
        except HttpResponseError as exc:
            raise StorageError(
                f"Failed to update dedup status in table '{self._table_name}'"
            ) from exc

    async def ping(self) -> bool:
        """Read-only readiness check querying zero entities."""
        try:
            async for _ in self._table.list_entities(results_per_page=1):
                break
            return True
        except Exception as exc:
            logger.warning("Dedup table readiness ping failed: %s", type(exc).__name__)
            return False

    async def close(self) -> None:
        await self._table.close()
        await self._service.close()
