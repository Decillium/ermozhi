"""Narrow async ports (`typing.Protocol`) and typed storage exceptions (DIP & ISP)."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Protocol, runtime_checkable

from src.contracts.v1 import (
    ClarificationSession,
    DeliveryTarget,
    EncryptedDeliveryTarget,
    IntelligenceInput,
    IntelligenceOutput,
    ProcessingStatus,
    SecurityVerdict,
    WorkItemEnvelope,
)


class StorageError(Exception):
    """Base exception for storage, queue, and table adapter failures."""


class ConcurrencyConflictError(StorageError):
    """Raised when an optimistic concurrency ETag precondition fails (HTTP 412)."""


class QueuePayloadTooLargeError(StorageError):
    """Raised when a serialized queue payload exceeds the 48 KB raw JSON limit."""


class StorageAuthError(StorageError):
    """Raised when storage authentication mode violates environment policy."""


@runtime_checkable
class QueueMessage(Protocol):
    """Received message lease wrapper returned by `WorkQueue.receive()`."""

    @property
    def message_id(self) -> str: ...

    @property
    def pop_receipt(self) -> str: ...

    @property
    def dequeue_count(self) -> int: ...

    @property
    def inserted_at(self) -> datetime: ...

    @property
    def payload(self) -> WorkItemEnvelope: ...


@runtime_checkable
class ObjectStore(Protocol):
    """Async blob object store for market snapshots and redacted audit events."""

    async def put_json(
        self,
        container: str,
        path: str,
        data: Any,
        *,
        if_match: str | None = None,
    ) -> str: ...

    async def get_json(
        self,
        container: str,
        path: str,
    ) -> tuple[Any | None, str | None]: ...

    async def put_bytes(
        self,
        container: str,
        path: str,
        data: bytes,
        *,
        content_type: str,
    ) -> str: ...

    async def get_bytes(self, container: str, path: str) -> bytes | None: ...

    async def exists(self, container: str, path: str) -> bool: ...

    async def list_prefix(
        self,
        container: str,
        prefix: str,
        *,
        limit: int | None = None,
    ) -> list[str]: ...

    async def delete(self, container: str, path: str) -> bool: ...

    async def ping(self) -> bool: ...


@runtime_checkable
class WorkQueue(Protocol):
    """Async work queue providing visibility-timeout leases, retries, and DLQ."""

    async def enqueue(self, envelope: WorkItemEnvelope) -> str: ...

    async def receive(
        self,
        *,
        max_messages: int = 1,
        visibility_timeout: int = 90,
    ) -> list[QueueMessage]: ...

    async def renew_visibility(
        self,
        msg: QueueMessage,
        *,
        visibility_timeout: int = 90,
    ) -> str: ...

    async def delete(self, msg: QueueMessage) -> None: ...

    async def dead_letter(
        self,
        msg: QueueMessage,
        *,
        reason: str,
        error_code: str,
    ) -> str: ...

    async def list_dead_letters(self, *, limit: int = 50) -> list[dict[str, Any]]: ...

    async def requeue_dead_letter(
        self,
        dlq_message_id: str,
        *,
        operator: str,
        reason: str,
    ) -> str: ...

    async def purge_expired_dead_letters(
        self,
        *,
        cutoff: datetime,
        limit: int = 100,
    ) -> int: ...

    async def ping(self) -> bool: ...


@runtime_checkable
class DedupStore(Protocol):
    """Atomic webhook deduplication store backed by Azure Table `create_entity`."""

    async def try_claim(
        self,
        provider: str,
        provider_message_id: str,
        *,
        message_id: str,
        event_id: str,
        participant_ref: str,
        received_at: str,
    ) -> tuple[bool, dict[str, Any] | None]: ...

    async def mark_status(
        self,
        provider: str,
        provider_message_id: str,
        status: ProcessingStatus,
    ) -> None: ...

    async def ping(self) -> bool: ...


@runtime_checkable
class SessionStore(Protocol):
    """15-minute multi-turn clarification session store with ETag concurrency."""

    async def get_active(
        self,
        participant_ref: str,
        *,
        now: datetime,
    ) -> tuple[ClarificationSession | None, str | None]: ...

    async def upsert(
        self,
        session: ClarificationSession,
        *,
        etag: str | None = None,
    ) -> str: ...

    async def delete(self, participant_ref: str, session_id: str | None = None) -> None: ...

    async def purge_expired(self, *, now: datetime, limit: int = 500) -> int: ...


@runtime_checkable
class StatusStore(Protocol):
    """Append-only delivery status store (zero lost-update RMW races)."""

    async def append_transition(
        self,
        wamid: str,
        participant_ref: str,
        *,
        status: str,
        occurred_at: str,
        error_code: str | None = None,
    ) -> None: ...

    async def purge_older_than(self, *, cutoff: datetime, limit: int = 500) -> int: ...


@runtime_checkable
class TargetCipher(Protocol):
    """Envelope encryption port for ephemeral delivery targets."""

    @property
    def active_key_id(self) -> str: ...

    def encrypt(
        self,
        target: DeliveryTarget,
        *,
        aad: bytes,
    ) -> EncryptedDeliveryTarget: ...

    def decrypt(
        self,
        encrypted: EncryptedDeliveryTarget,
        *,
        aad: bytes,
    ) -> DeliveryTarget: ...


@runtime_checkable
class SecurityEvaluator(Protocol):
    """Stage 1A zero-LLM deterministic security gate port."""

    def evaluate_inbound(
        self,
        *,
        kind: str,
        text: str | None = None,
        participant_ref: str = "",
        media_mime: str | None = None,
        media_size_bytes: int | None = None,
        media_duration_sec: float | None = None,
        rate_ratio: float = 0.0,
        recent_duplicate_count: int = 0,
        is_rate_limited: bool = False,
    ) -> SecurityVerdict: ...


@runtime_checkable
class MediaChannel(Protocol):
    """Outbound/inbound WhatsApp Cloud API media and messaging port."""

    async def fetch_media(
        self,
        media_id: str,
        *,
        expected_mime: str | None = None,
    ) -> tuple[bytes, str]: ...

    async def upload_media(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/mpeg",
        filename: str = "reply.mp3",
    ) -> str: ...

    async def send_text(
        self,
        target: DeliveryTarget,
        text: str,
        *,
        inbound_timestamp: datetime | None = None,
        template_name: str | None = None,
        template_params: list[dict[str, Any]] | None = None,
    ) -> str: ...

    async def send_audio(self, target: DeliveryTarget, media_id: str) -> str: ...


@runtime_checkable
class ExtractionProvider(Protocol):
    """Stage 1B single-call multimodal entity extraction port."""

    async def extract_from_text(
        self,
        inp: IntelligenceInput,
        *,
        sanitized_text: str,
    ) -> IntelligenceOutput: ...

    async def extract_from_audio(
        self,
        inp: IntelligenceInput,
        *,
        audio_bytes: bytes,
        mime_type: str,
    ) -> IntelligenceOutput: ...
