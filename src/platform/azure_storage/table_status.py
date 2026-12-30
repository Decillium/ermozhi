"""Append-only Azure Table Storage delivery status adapter (`DeliveryStatuses`)."""

from __future__ import annotations

import contextlib
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from azure.core.exceptions import HttpResponseError, ResourceExistsError
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient, TableServiceClient

from src.platform.azure_storage.paths import validate_table_key
from src.platform.ports import StorageError

_NON_KEY_RE: re.Pattern[str] = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_status_token(value: str, *, max_len: int = 96) -> str:
    cleaned = _NON_KEY_RE.sub("_", value.strip()).strip("_")
    return (cleaned or "unknown")[:max_len]


def _compact_timestamp(iso_ts: str) -> str:
    parsed = datetime.fromisoformat(iso_ts.replace("Z", "+00:00"))
    return parsed.astimezone(UTC).strftime("%Y%m%dT%H%M%S%fZ")


class AsyncAzureStatusStore:
    """Append-only delivery status table eliminating read-modify-write lost updates."""

    def __init__(
        self,
        service_client: TableServiceClient,
        *,
        table_name: str = "DeliveryStatuses",
        retention_days: int = 30,
    ) -> None:
        self._service = service_client
        self._table_name = table_name
        self._retention_days = retention_days
        self._table: TableClient = service_client.get_table_client(table_name)

    async def ensure_table(self) -> None:
        """Idempotently create the delivery status table."""
        with contextlib.suppress(ResourceExistsError):
            await self._table.create_table()

    async def append_transition(
        self,
        wamid: str,
        participant_ref: str,
        *,
        status: str,
        occurred_at: str,
        error_code: str | None = None,
    ) -> None:
        parsed_dt = datetime.fromisoformat(occurred_at.replace("Z", "+00:00")).astimezone(UTC)
        pk = validate_table_key(parsed_dt.strftime("%Y-%m-%d"), field_name="date_partition")
        safe_wamid = _safe_status_token(wamid, max_len=96)
        safe_status = _safe_status_token(status.lower(), max_len=32)
        rk = validate_table_key(
            f"{safe_wamid}_{_compact_timestamp(occurred_at)}_{safe_status}",
            field_name="status_row_key",
        )
        expires_at = (parsed_dt + timedelta(days=self._retention_days)).isoformat()

        entity: dict[str, Any] = {
            "PartitionKey": pk,
            "RowKey": rk,
            "wamid": safe_wamid,
            "participant_ref": participant_ref,
            "status": safe_status,
            "error_code": error_code or "",
            "occurred_at": parsed_dt.isoformat(),
            "expires_at": expires_at,
        }
        try:
            await self._table.upsert_entity(entity=entity, mode=UpdateMode.REPLACE)
        except HttpResponseError as exc:
            raise StorageError(
                f"Failed to append delivery status in table '{self._table_name}'"
            ) from exc

    async def purge_older_than(self, *, cutoff: datetime, limit: int = 500) -> int:
        deleted = 0
        scanned = 0
        cutoff_utc = cutoff.astimezone(UTC) if cutoff.tzinfo else cutoff.replace(tzinfo=UTC)
        try:
            async for entity in self._table.list_entities(results_per_page=100):
                if scanned >= limit:
                    break
                scanned += 1
                ts_raw = entity.get("occurred_at")
                if isinstance(ts_raw, str):
                    row_dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00")).astimezone(UTC)
                    if row_dt < cutoff_utc:
                        await self._table.delete_entity(
                            partition_key=str(entity["PartitionKey"]),
                            row_key=str(entity["RowKey"]),
                        )
                        deleted += 1
            return deleted
        except HttpResponseError as exc:
            raise StorageError(f"Status purge failed in table '{self._table_name}'") from exc

    async def close(self) -> None:
        await self._table.close()
        await self._service.close()
