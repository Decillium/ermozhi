"""Azure Table Storage 15-minute multi-turn clarification session adapter (`ETag`)."""

from __future__ import annotations

import contextlib
import json
import logging
from datetime import datetime
from decimal import Decimal
from typing import Any

from azure.core import MatchConditions
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)
from azure.data.tables import UpdateMode
from azure.data.tables.aio import TableClient, TableServiceClient

from src.contracts.v1 import ClarificationSession, DraftExtraction
from src.platform.azure_storage.paths import validate_table_key
from src.platform.ports import ConcurrencyConflictError, StorageError

logger = logging.getLogger(__name__)


def _partition_for(participant_ref: str) -> str:
    safe_ref = validate_table_key(participant_ref, field_name="participant_ref")
    if len(safe_ref) < 2:
        raise StorageError("participant_ref must be at least 2 characters for table partitioning.")
    return safe_ref[:2]


def _serialize_session(session: ClarificationSession) -> dict[str, Any]:
    pk = _partition_for(session.participant_ref)
    rk = validate_table_key(session.participant_ref, field_name="participant_ref")
    return {
        "PartitionKey": pk,
        "RowKey": rk,
        "session_id": session.session_id,
        "crop": session.draft.crop or "",
        "variety": session.draft.variety or "",
        "offered_price": str(session.draft.offered_price) if session.draft.offered_price else "",
        "unit": session.draft.unit or "",
        "quantity": str(session.draft.quantity) if session.draft.quantity else "",
        "location": session.draft.location or "",
        "missing_fields_json": json.dumps(list(session.missing_fields)),
        "turn_count": session.turn_count,
        "locale_hint": session.locale_hint,
        "created_at": session.created_at.isoformat(),
        "updated_at": session.updated_at.isoformat(),
        "expires_at": session.expires_at.isoformat(),
    }


def _deserialize_session(entity: dict[str, Any]) -> ClarificationSession:
    raw_price = entity.get("offered_price") or ""
    raw_qty = entity.get("quantity") or ""
    missing_raw = entity.get("missing_fields_json") or "[]"
    missing_list = json.loads(missing_raw) if isinstance(missing_raw, str) else list(missing_raw)
    return ClarificationSession(
        session_id=str(entity["session_id"]),
        participant_ref=str(entity["RowKey"]),
        draft=DraftExtraction(
            crop=str(entity["crop"]) if entity.get("crop") else None,
            variety=str(entity["variety"]) if entity.get("variety") else None,
            offered_price=Decimal(str(raw_price)) if raw_price else None,
            unit=str(entity["unit"]) if entity.get("unit") else None,
            quantity=Decimal(str(raw_qty)) if raw_qty else None,
            location=str(entity["location"]) if entity.get("location") else None,
        ),
        missing_fields=tuple(str(item) for item in missing_list),
        turn_count=int(entity.get("turn_count", 1)),
        locale_hint=str(entity.get("locale_hint", "ta-IN")),
        created_at=datetime.fromisoformat(str(entity["created_at"])),
        updated_at=datetime.fromisoformat(str(entity["updated_at"])),
        expires_at=datetime.fromisoformat(str(entity["expires_at"])),
    )


class AsyncAzureSessionStore:
    """Optimistic-concurrency Azure Table store for 15-minute clarification drafts."""

    def __init__(
        self,
        service_client: TableServiceClient,
        *,
        table_name: str = "ClarificationSessions",
    ) -> None:
        self._service = service_client
        self._table_name = table_name
        self._table: TableClient = service_client.get_table_client(table_name)

    async def ensure_table(self) -> None:
        """Idempotently create the sessions table."""
        with contextlib.suppress(ResourceExistsError):
            await self._table.create_table()

    async def get_active(
        self,
        participant_ref: str,
        *,
        now: datetime,
    ) -> tuple[ClarificationSession | None, str | None]:
        pk = _partition_for(participant_ref)
        rk = validate_table_key(participant_ref, field_name="participant_ref")
        try:
            entity = await self._table.get_entity(partition_key=pk, row_key=rk)
        except ResourceNotFoundError:
            return None, None
        except HttpResponseError as exc:
            raise StorageError(f"Session read failed in table '{self._table_name}'") from exc

        session = _deserialize_session(dict(entity))
        if session.is_expired(now=now):
            return None, None

        metadata = getattr(entity, "metadata", {}) or {}
        etag = metadata.get("etag") if isinstance(metadata, dict) else None
        return session, str(etag) if etag is not None else None

    async def upsert(
        self,
        session: ClarificationSession,
        *,
        etag: str | None = None,
    ) -> str:
        entity = _serialize_session(session)
        try:
            if etag is not None:
                resp = await self._table.update_entity(
                    entity=entity,
                    mode=UpdateMode.REPLACE,
                    etag=etag,
                    match_condition=MatchConditions.IfNotModified,
                )
            else:
                resp = await self._table.upsert_entity(entity=entity, mode=UpdateMode.REPLACE)
            return str(resp.get("etag", ""))
        except ResourceModifiedError as exc:
            raise ConcurrencyConflictError(
                f"ETag conflict updating session for '{session.participant_ref}'."
            ) from exc
        except HttpResponseError as exc:
            if exc.status_code == 412:
                raise ConcurrencyConflictError(
                    f"Precondition failed updating session for '{session.participant_ref}'."
                ) from exc
            raise StorageError(f"Session upsert failed in table '{self._table_name}'") from exc

    async def delete(self, participant_ref: str, session_id: str | None = None) -> None:
        pk = _partition_for(participant_ref)
        rk = validate_table_key(participant_ref, field_name="participant_ref")
        try:
            if session_id is not None:
                existing = await self._table.get_entity(partition_key=pk, row_key=rk)
                if str(existing.get("session_id", "")) != session_id:
                    return
            await self._table.delete_entity(partition_key=pk, row_key=rk)
        except ResourceNotFoundError:
            return
        except HttpResponseError as exc:
            raise StorageError(f"Session delete failed in table '{self._table_name}'") from exc

    async def purge_expired(self, *, now: datetime, limit: int = 500) -> int:
        deleted = 0
        scanned = 0
        try:
            async for entity in self._table.list_entities(results_per_page=100):
                if scanned >= limit:
                    break
                scanned += 1
                exp_raw = entity.get("expires_at")
                if isinstance(exp_raw, str) and now >= datetime.fromisoformat(exp_raw):
                    await self._table.delete_entity(
                        partition_key=str(entity["PartitionKey"]),
                        row_key=str(entity["RowKey"]),
                    )
                    deleted += 1
            return deleted
        except HttpResponseError as exc:
            raise StorageError(f"Session purge failed in table '{self._table_name}'") from exc

    async def close(self) -> None:
        await self._table.close()
        await self._service.close()
