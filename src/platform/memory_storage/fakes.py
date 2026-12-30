"""Honest async in-memory fakes enforcing identical validation, ETag, and visibility rules."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from src.contracts.v1 import (
    ClarificationSession,
    ProcessingStatus,
    ReplayMetadata,
    WorkItemEnvelope,
)
from src.platform.azure_storage.paths import (
    validate_blob_path,
    validate_blob_prefix,
    validate_container_name,
    validate_table_key,
)
from src.platform.azure_storage.queue_store import MAX_QUEUE_RAW_JSON_BYTES
from src.platform.ports import (
    ConcurrencyConflictError,
    QueueMessage,
    QueuePayloadTooLargeError,
    StorageError,
)


def _next_etag(counter: list[int]) -> str:
    counter[0] += 1
    return f'W/"v{counter[0]}"'


class InMemoryObjectStore:
    """In-memory `ObjectStore` with path validation and strict ETag conditional writes."""

    def __init__(self, *, healthy: bool = True) -> None:
        self._blobs: dict[tuple[str, str], tuple[bytes, str, str]] = {}
        self._etag_seq = [0]
        self._healthy = healthy

    async def put_json(
        self,
        container: str,
        path: str,
        data: Any,
        *,
        if_match: str | None = None,
    ) -> str:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        key = (safe_container, safe_path)

        if if_match is not None:
            current = self._blobs.get(key)
            if current is None or current[2] != if_match:
                raise ConcurrencyConflictError(
                    f"ETag mismatch writing '{safe_container}/{safe_path}'."
                )

        raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        etag = _next_etag(self._etag_seq)
        self._blobs[key] = (raw, "application/json; charset=utf-8", etag)
        return etag

    async def get_json(
        self,
        container: str,
        path: str,
    ) -> tuple[Any | None, str | None]:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        entry = self._blobs.get((safe_container, safe_path))
        if entry is None:
            return None, None
        return json.loads(entry[0].decode("utf-8")), entry[2]

    async def put_bytes(
        self,
        container: str,
        path: str,
        data: bytes,
        *,
        content_type: str,
    ) -> str:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        etag = _next_etag(self._etag_seq)
        self._blobs[(safe_container, safe_path)] = (bytes(data), content_type, etag)
        return etag

    async def get_bytes(self, container: str, path: str) -> bytes | None:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        entry = self._blobs.get((safe_container, safe_path))
        return None if entry is None else bytes(entry[0])

    async def exists(self, container: str, path: str) -> bool:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        return (safe_container, safe_path) in self._blobs

    async def list_prefix(
        self,
        container: str,
        prefix: str,
        *,
        limit: int | None = None,
    ) -> list[str]:
        safe_container = validate_container_name(container)
        safe_prefix = validate_blob_prefix(prefix)
        matched = sorted(
            path
            for (cont, path) in self._blobs
            if cont == safe_container and path.startswith(safe_prefix)
        )
        return matched if limit is None else matched[:limit]

    async def delete(self, container: str, path: str) -> bool:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        return self._blobs.pop((safe_container, safe_path), None) is not None

    async def ping(self) -> bool:
        return self._healthy


@dataclass(frozen=True)
class InMemoryQueueMessage:
    """Immutable received message handle for `InMemoryWorkQueue`."""

    message_id: str
    pop_receipt: str
    dequeue_count: int
    inserted_at: datetime
    payload: WorkItemEnvelope


@dataclass
class _StoredQueueItem:
    message_id: str
    raw_json: bytes
    inserted_at: datetime
    visible_at: float
    dequeue_count: int = 0
    pop_receipt: str | None = None


class InMemoryWorkQueue:
    """In-memory `WorkQueue` with real visibility-timeout clock, dequeue_count, and DLQ."""

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        healthy: bool = True,
    ) -> None:
        self._clock = clock
        self._healthy = healthy
        self._lock = asyncio.Lock()
        self._inbound: list[_StoredQueueItem] = []
        self._dlq: list[_StoredQueueItem] = []

    def _check_size(self, raw: bytes) -> None:
        if len(raw) > MAX_QUEUE_RAW_JSON_BYTES:
            raise QueuePayloadTooLargeError(
                f"Queue payload size {len(raw)} exceeds maximum {MAX_QUEUE_RAW_JSON_BYTES} bytes."
            )

    async def enqueue(self, envelope: WorkItemEnvelope) -> str:
        raw = envelope.model_dump_json().encode("utf-8")
        self._check_size(raw)
        async with self._lock:
            msg_id = f"qmsg_{uuid.uuid4().hex[:12]}"
            self._inbound.append(
                _StoredQueueItem(
                    message_id=msg_id,
                    raw_json=raw,
                    inserted_at=datetime.now(UTC),
                    visible_at=self._clock(),
                )
            )
            return msg_id

    async def receive(
        self,
        *,
        max_messages: int = 1,
        visibility_timeout: int = 90,
    ) -> list[QueueMessage]:
        now = self._clock()
        received: list[QueueMessage] = []
        async with self._lock:
            for item in self._inbound:
                if len(received) >= max_messages:
                    break
                if item.visible_at <= now:
                    item.dequeue_count += 1
                    item.pop_receipt = f"pop_{uuid.uuid4().hex[:12]}"
                    item.visible_at = now + visibility_timeout
                    envelope = WorkItemEnvelope.model_validate_json(item.raw_json)
                    received.append(
                        InMemoryQueueMessage(
                            message_id=item.message_id,
                            pop_receipt=item.pop_receipt,
                            dequeue_count=item.dequeue_count,
                            inserted_at=item.inserted_at,
                            payload=envelope,
                        )
                    )
        return received

    async def renew_visibility(
        self,
        msg: QueueMessage,
        *,
        visibility_timeout: int = 90,
    ) -> str:
        now = self._clock()
        async with self._lock:
            for item in self._inbound:
                if item.message_id == msg.message_id and item.pop_receipt == msg.pop_receipt:
                    new_receipt = f"pop_{uuid.uuid4().hex[:12]}"
                    item.pop_receipt = new_receipt
                    item.visible_at = now + visibility_timeout
                    return new_receipt
        raise StorageError(f"Message '{msg.message_id}' lease not found or pop_receipt stale.")

    async def delete(self, msg: QueueMessage) -> None:
        async with self._lock:
            for idx, item in enumerate(self._inbound):
                if item.message_id == msg.message_id and item.pop_receipt == msg.pop_receipt:
                    del self._inbound[idx]
                    return
        raise StorageError(f"Message '{msg.message_id}' not found or pop_receipt stale.")

    async def dead_letter(
        self,
        msg: QueueMessage,
        *,
        reason: str,
        error_code: str,
    ) -> str:
        dlq_id = f"dlq_{uuid.uuid4().hex[:12]}"
        record = {
            "dlq_id": dlq_id,
            "original_message_id": msg.payload.message_id,
            "queue_message_id": msg.message_id,
            "dequeue_count": msg.dequeue_count,
            "reason": reason[:512],
            "error_code": error_code[:64],
            "dead_lettered_at": datetime.now(UTC).isoformat(),
            "envelope": msg.payload.model_dump(mode="json"),
        }
        raw = json.dumps(record, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        self._check_size(raw)

        async with self._lock:
            found_idx: int | None = None
            for idx, item in enumerate(self._inbound):
                if item.message_id == msg.message_id and item.pop_receipt == msg.pop_receipt:
                    found_idx = idx
                    break
            if found_idx is None:
                raise StorageError(f"Message '{msg.message_id}' lease invalid for dead-letter.")
            self._dlq.append(
                _StoredQueueItem(
                    message_id=dlq_id,
                    raw_json=raw,
                    inserted_at=datetime.now(UTC),
                    visible_at=self._clock(),
                )
            )
            del self._inbound[found_idx]
            return dlq_id

    async def list_dead_letters(self, *, limit: int = 50) -> list[dict[str, Any]]:
        async with self._lock:
            result: list[dict[str, Any]] = []
            for item in self._dlq[:limit]:
                parsed: dict[str, Any] = json.loads(item.raw_json.decode("utf-8"))
                parsed["dlq_message_id"] = item.message_id
                result.append(parsed)
            return result

    async def requeue_dead_letter(
        self,
        dlq_message_id: str,
        *,
        operator: str,
        reason: str,
    ) -> str:
        async with self._lock:
            for idx, item in enumerate(self._dlq):
                record: dict[str, Any] = json.loads(item.raw_json.decode("utf-8"))
                if item.message_id == dlq_message_id or record.get("dlq_id") == dlq_message_id:
                    envelope = WorkItemEnvelope.model_validate(record["envelope"]).model_copy(
                        update={
                            "attempt": 1,
                            "replay_metadata": ReplayMetadata(
                                replayed_at=datetime.now(UTC),
                                replayed_by=operator,
                                reason=reason,
                                original_event_id=record.get("envelope", {}).get("event_id"),
                            ),
                        }
                    )
                    raw = envelope.model_dump_json().encode("utf-8")
                    new_id = f"qmsg_{uuid.uuid4().hex[:12]}"
                    self._inbound.append(
                        _StoredQueueItem(
                            message_id=new_id,
                            raw_json=raw,
                            inserted_at=datetime.now(UTC),
                            visible_at=self._clock(),
                        )
                    )
                    del self._dlq[idx]
                    return new_id
        raise StorageError(f"Dead-letter message '{dlq_message_id}' not found.")

    async def purge_expired_dead_letters(
        self,
        *,
        cutoff: datetime,
        limit: int = 100,
    ) -> int:
        deleted = 0
        kept: list[_StoredQueueItem] = []
        async with self._lock:
            for item in self._dlq:
                if deleted < limit:
                    record: dict[str, Any] = json.loads(item.raw_json.decode("utf-8"))
                    dlq_dt = datetime.fromisoformat(
                        str(record["dead_lettered_at"]).replace("Z", "+00:00")
                    )
                    if dlq_dt < cutoff:
                        deleted += 1
                        continue
                kept.append(item)
            self._dlq = kept
        return deleted

    async def ping(self) -> bool:
        return self._healthy


class InMemoryDedupStore:
    """Atomic in-memory `DedupStore` simulating Table `create_entity` semantics."""

    def __init__(self, *, healthy: bool = True) -> None:
        self._rows: dict[tuple[str, str], dict[str, Any]] = {}
        self._lock = asyncio.Lock()
        self._healthy = healthy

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
        pk = validate_table_key(provider.strip().lower(), field_name="provider")
        rk = validate_table_key(provider_message_id.strip(), field_name="provider_message_id")
        async with self._lock:
            if (pk, rk) in self._rows:
                return False, dict(self._rows[(pk, rk)])
            self._rows[(pk, rk)] = {
                "PartitionKey": pk,
                "RowKey": rk,
                "message_id": message_id,
                "event_id": event_id,
                "participant_ref": participant_ref,
                "status": ProcessingStatus.ACCEPTED.value,
                "received_at": received_at,
            }
            return True, None

    async def mark_status(
        self,
        provider: str,
        provider_message_id: str,
        status: ProcessingStatus,
    ) -> None:
        pk = validate_table_key(provider.strip().lower(), field_name="provider")
        rk = validate_table_key(provider_message_id.strip(), field_name="provider_message_id")
        async with self._lock:
            if (pk, rk) in self._rows:
                self._rows[(pk, rk)]["status"] = status.value

    async def ping(self) -> bool:
        return self._healthy


class InMemorySessionStore:
    """In-memory `SessionStore` with real ETag 412 conflict detection and TTL expiry."""

    def __init__(self) -> None:
        self._sessions: dict[str, tuple[ClarificationSession, str]] = {}
        self._etag_seq = [0]
        self._lock = asyncio.Lock()

    async def get_active(
        self,
        participant_ref: str,
        *,
        now: datetime,
    ) -> tuple[ClarificationSession | None, str | None]:
        validate_table_key(participant_ref, field_name="participant_ref")
        async with self._lock:
            entry = self._sessions.get(participant_ref)
            if entry is None:
                return None, None
            session, etag = entry
            if session.is_expired(now=now):
                return None, None
            return session, etag

    async def upsert(
        self,
        session: ClarificationSession,
        *,
        etag: str | None = None,
    ) -> str:
        validate_table_key(session.participant_ref, field_name="participant_ref")
        async with self._lock:
            if etag is not None:
                current = self._sessions.get(session.participant_ref)
                if current is None or current[1] != etag:
                    raise ConcurrencyConflictError(
                        f"ETag conflict updating session for '{session.participant_ref}'."
                    )
            new_etag = _next_etag(self._etag_seq)
            self._sessions[session.participant_ref] = (session, new_etag)
            return new_etag

    async def delete(self, participant_ref: str, session_id: str | None = None) -> None:
        validate_table_key(participant_ref, field_name="participant_ref")
        async with self._lock:
            entry = self._sessions.get(participant_ref)
            if entry is None:
                return
            if session_id is not None and entry[0].session_id != session_id:
                return
            del self._sessions[participant_ref]

    async def purge_expired(self, *, now: datetime, limit: int = 500) -> int:
        deleted = 0
        async with self._lock:
            for ref in list(self._sessions.keys()):
                if deleted >= limit:
                    break
                session, _ = self._sessions[ref]
                if session.is_expired(now=now):
                    del self._sessions[ref]
                    deleted += 1
        return deleted


class InMemoryStatusStore:
    """Append-only in-memory `StatusStore` mirroring immutable Table Storage rows."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], dict[str, Any]] = {}
        self._lock = asyncio.Lock()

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
        pk = parsed_dt.strftime("%Y-%m-%d")
        rk = f"{wamid}_{parsed_dt.strftime('%Y%m%dT%H%M%S%fZ')}_{status.lower()}"
        async with self._lock:
            self._rows[(pk, rk)] = {
                "PartitionKey": pk,
                "RowKey": rk,
                "wamid": wamid,
                "participant_ref": participant_ref,
                "status": status.lower(),
                "error_code": error_code or "",
                "occurred_at": parsed_dt.isoformat(),
            }

    def all_rows(self) -> list[dict[str, Any]]:
        """Inspection helper for unit test assertions."""
        return list(self._rows.values())

    async def purge_older_than(self, *, cutoff: datetime, limit: int = 500) -> int:
        cutoff_utc = cutoff.astimezone(UTC) if cutoff.tzinfo else cutoff.replace(tzinfo=UTC)
        deleted = 0
        async with self._lock:
            for key in list(self._rows.keys()):
                if deleted >= limit:
                    break
                row_dt = datetime.fromisoformat(str(self._rows[key]["occurred_at"]))
                if row_dt < cutoff_utc:
                    del self._rows[key]
                    deleted += 1
        return deleted
