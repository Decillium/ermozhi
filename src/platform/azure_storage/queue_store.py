"""Async Azure Storage Queue adapter (Base64 encoded, KEDA-compatible, 48 KB cap, DLQ)."""

from __future__ import annotations

import contextlib
import json
import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from azure.core.exceptions import HttpResponseError, ResourceExistsError
from azure.storage.queue import BinaryBase64DecodePolicy, BinaryBase64EncodePolicy
from azure.storage.queue.aio import QueueClient, QueueServiceClient

from src.contracts.v1 import ReplayMetadata, WorkItemEnvelope
from src.platform.ports import QueueMessage, QueuePayloadTooLargeError, StorageError

logger = logging.getLogger(__name__)

# Azure Queue limit is 64 KB after Base64 encoding (~33% overhead -> cap raw JSON at 48 KB)
MAX_QUEUE_RAW_JSON_BYTES = 48 * 1024


@dataclass(frozen=True)
class AzureQueueMessage:
    """Immutable received Azure Storage Queue message wrapper."""

    message_id: str
    pop_receipt: str
    dequeue_count: int
    inserted_at: datetime
    payload: WorkItemEnvelope


def _serialize_payload_checked(data: dict[str, Any] | WorkItemEnvelope) -> bytes:
    """Serialize JSON payload to UTF-8 bytes and enforce the 48 KB pre-Base64 cap."""
    raw = (
        data.model_dump_json().encode("utf-8")
        if isinstance(data, WorkItemEnvelope)
        else json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    )
    if len(raw) > MAX_QUEUE_RAW_JSON_BYTES:
        raise QueuePayloadTooLargeError(
            f"Queue payload size {len(raw)} bytes exceeds maximum {MAX_QUEUE_RAW_JSON_BYTES} bytes."
        )
    return raw


def _make_b64_queue_client(service_client: QueueServiceClient, queue_name: str) -> QueueClient:
    return service_client.get_queue_client(
        queue_name,
        message_encode_policy=BinaryBase64EncodePolicy(),
        message_decode_policy=BinaryBase64DecodePolicy(),
    )


class AsyncAzureWorkQueue:
    """Azure Storage Queue implementation of `WorkQueue` with Base64 encoding and DLQ."""

    def __init__(
        self,
        service_client: QueueServiceClient,
        *,
        inbound_queue: str = "inbound-work",
        dlq_queue: str = "inbound-dlq",
    ) -> None:
        self._service = service_client
        self._inbound_name = inbound_queue
        self._dlq_name = dlq_queue
        self._inbound: QueueClient = _make_b64_queue_client(service_client, inbound_queue)
        self._dlq: QueueClient = _make_b64_queue_client(service_client, dlq_queue)

    async def ensure_queues(self) -> None:
        """Idempotently create inbound and dead-letter queues."""
        for client in (self._inbound, self._dlq):
            with contextlib.suppress(ResourceExistsError):
                await client.create_queue()

    async def enqueue(self, envelope: WorkItemEnvelope) -> str:
        raw_bytes = _serialize_payload_checked(envelope)
        try:
            sent = await self._inbound.send_message(raw_bytes)
            return str(sent.id)
        except HttpResponseError as exc:
            raise StorageError(f"Failed to enqueue message to '{self._inbound_name}'") from exc

    async def receive(
        self,
        *,
        max_messages: int = 1,
        visibility_timeout: int = 90,
    ) -> list[QueueMessage]:
        capped = max(1, min(max_messages, 32))
        received: list[QueueMessage] = []
        try:
            async for msg in self._inbound.receive_messages(
                messages_per_page=capped,
                max_messages=capped,
                visibility_timeout=visibility_timeout,
            ):
                content = msg.content
                raw = content if isinstance(content, bytes) else str(content).encode("utf-8")
                envelope = WorkItemEnvelope.model_validate_json(raw)
                inserted = msg.inserted_on or datetime.now(UTC)
                received.append(
                    AzureQueueMessage(
                        message_id=str(msg.id),
                        pop_receipt=str(msg.pop_receipt),
                        dequeue_count=int(msg.dequeue_count or 1),
                        inserted_at=inserted,
                        payload=envelope,
                    )
                )
            return received
        except HttpResponseError as exc:
            raise StorageError(f"Failed to receive from '{self._inbound_name}'") from exc

    async def renew_visibility(
        self,
        msg: QueueMessage,
        *,
        visibility_timeout: int = 90,
    ) -> str:
        try:
            updated = await self._inbound.update_message(
                msg.message_id,
                pop_receipt=msg.pop_receipt,
                visibility_timeout=visibility_timeout,
            )
            return str(updated.pop_receipt)
        except HttpResponseError as exc:
            raise StorageError(
                f"Failed to renew visibility timeout for message '{msg.message_id}'"
            ) from exc

    async def delete(self, msg: QueueMessage) -> None:
        try:
            await self._inbound.delete_message(msg.message_id, pop_receipt=msg.pop_receipt)
        except HttpResponseError as exc:
            raise StorageError(
                f"Failed to delete message '{msg.message_id}' from '{self._inbound_name}'"
            ) from exc

    async def dead_letter(
        self,
        msg: QueueMessage,
        *,
        reason: str,
        error_code: str,
    ) -> str:
        dlq_id = f"dlq_{uuid.uuid4().hex[:12]}"
        record: dict[str, Any] = {
            "dlq_id": dlq_id,
            "original_message_id": msg.payload.message_id,
            "queue_message_id": msg.message_id,
            "dequeue_count": msg.dequeue_count,
            "reason": reason[:512],
            "error_code": error_code[:64],
            "dead_lettered_at": datetime.now(UTC).isoformat(),
            "envelope": msg.payload.model_dump(mode="json"),
        }
        raw_bytes = _serialize_payload_checked(record)
        try:
            sent = await self._dlq.send_message(raw_bytes)
            await self._inbound.delete_message(msg.message_id, pop_receipt=msg.pop_receipt)
            return str(sent.id)
        except HttpResponseError as exc:
            raise StorageError(f"Failed to dead-letter message '{msg.payload.message_id}'") from exc

    async def list_dead_letters(self, *, limit: int = 50) -> list[dict[str, Any]]:
        capped = max(1, min(limit, 32))
        items: list[dict[str, Any]] = []
        try:
            peeked = await self._dlq.peek_messages(max_messages=capped)
            for msg in peeked:
                raw = msg.content if isinstance(msg.content, bytes) else str(msg.content).encode()
                parsed = json.loads(raw.decode("utf-8"))
                parsed["dlq_message_id"] = str(msg.id)
                items.append(parsed)
            return items
        except (HttpResponseError, json.JSONDecodeError) as exc:
            raise StorageError(f"Failed to peek DLQ '{self._dlq_name}'") from exc

    async def requeue_dead_letter(
        self,
        dlq_message_id: str,
        *,
        operator: str,
        reason: str,
    ) -> str:
        found_msg: Any | None = None
        found_record: dict[str, Any] | None = None
        to_release: list[Any] = []

        async for msg in self._dlq.receive_messages(
            messages_per_page=32,
            max_messages=32,
            visibility_timeout=30,
        ):
            raw = msg.content if isinstance(msg.content, bytes) else str(msg.content).encode()
            record: dict[str, Any] = json.loads(raw.decode("utf-8"))
            if str(msg.id) == dlq_message_id or record.get("dlq_id") == dlq_message_id:
                found_msg = msg
                found_record = record
                break
            to_release.append(msg)

        for other in to_release:
            await self._dlq.update_message(other.id, other.pop_receipt, visibility_timeout=0)

        if found_msg is None or found_record is None:
            raise StorageError(f"Dead-letter message '{dlq_message_id}' not found.")

        envelope = WorkItemEnvelope.model_validate(found_record["envelope"]).model_copy(
            update={
                "attempt": 1,
                "replay_metadata": ReplayMetadata(
                    replayed_at=datetime.now(UTC),
                    replayed_by=operator,
                    reason=reason,
                    original_event_id=found_record.get("envelope", {}).get("event_id"),
                ),
            }
        )
        new_id = await self.enqueue(envelope)
        await self._dlq.delete_message(found_msg.id, pop_receipt=found_msg.pop_receipt)
        return new_id

    async def purge_expired_dead_letters(
        self,
        *,
        cutoff: datetime,
        limit: int = 100,
    ) -> int:
        deleted = 0
        scanned = 0
        to_release: list[Any] = []

        while scanned < limit:
            batch_size = min(32, limit - scanned)
            batch_found = 0
            async for msg in self._dlq.receive_messages(
                messages_per_page=batch_size,
                max_messages=batch_size,
                visibility_timeout=30,
            ):
                batch_found += 1
                scanned += 1
                raw = msg.content if isinstance(msg.content, bytes) else str(msg.content).encode()
                record: dict[str, Any] = json.loads(raw.decode("utf-8"))
                ts_raw = record.get("dead_lettered_at")
                should_delete = False
                if isinstance(ts_raw, str):
                    dlq_dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
                    should_delete = dlq_dt < cutoff
                if should_delete:
                    await self._dlq.delete_message(msg.id, pop_receipt=msg.pop_receipt)
                    deleted += 1
                else:
                    to_release.append(msg)
            if batch_found == 0:
                break

        for other in to_release:
            await self._dlq.update_message(other.id, other.pop_receipt, visibility_timeout=0)

        return deleted

    async def ping(self) -> bool:
        """Read-only readiness check verifying queue properties."""
        try:
            await self._inbound.get_queue_properties()
            await self._dlq.get_queue_properties()
            return True
        except Exception as exc:
            logger.warning("Work queue readiness ping failed: %s", type(exc).__name__)
            return False

    async def close(self) -> None:
        await self._inbound.close()
        await self._dlq.close()
        await self._service.close()
