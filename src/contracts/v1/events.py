"""Inbound event, lifecycle status, and strongly typed queue envelope contracts."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from src.contracts.v1.common import EncryptedDeliveryTarget
from src.contracts.v1.security import SecurityVerdict


class ProcessingStatus(StrEnum):
    """Canonical lifecycle status for an inbound message / event."""

    ACCEPTED = "ACCEPTED"
    PROCESSING = "PROCESSING"
    WAITING_FOR_CLARIFICATION = "WAITING_FOR_CLARIFICATION"
    DELIVERED = "DELIVERED"
    REFUSED_SECURITY = "REFUSED_SECURITY"
    DROPPED_SPAM = "DROPPED_SPAM"
    FAILED = "FAILED"
    DEAD_LETTERED = "DEAD_LETTERED"


class InboundInput(BaseModel):
    """Payload details for an inbound farmer message."""

    model_config = ConfigDict(frozen=True)

    kind: str = Field(..., description="'text' or 'audio'")
    text: str | None = Field(default=None, description="Raw text content if text message")
    media_id: str | None = Field(default=None, description="Meta Graph API media ID if audio")
    media_ref: str | None = Field(default=None, description="Optional storage ref/URI to media")
    media_content_type: str | None = Field(default=None, description="MIME type of media asset")
    media_duration_seconds: float | None = Field(
        default=None, ge=0.0, description="Duration in seconds if audio"
    )


class CanonicalInboundMessage(BaseModel):
    """Channel-agnostic canonical representation of an incoming farmer message.

    Contains NO cleartext phone number or BSUID — only the keyed HMAC-SHA256 `participant_ref`.
    """

    model_config = ConfigDict(frozen=True)

    message_id: str = Field(..., description="Unique internal message identifier")
    channel: str = Field(default="whatsapp", description="Ingress channel (e.g. whatsapp)")
    provider: str = Field(default="meta_whatsapp", description="Provider identifier")
    provider_message_id: str = Field(..., description="Provider-assigned message ID")
    participant_ref: str = Field(..., description="Keyed HMAC-SHA256 participant reference")
    conversation_ref: str = Field(..., description="Pseudonymous conversation reference")
    input: InboundInput = Field(..., description="Input payload content")
    received_at: str = Field(..., description="ISO 8601 UTC timestamp received by gateway")
    locale_hint: str = Field(default="ta-IN", description="Language/locale hint")
    correlation_id: str = Field(..., description="Distributed tracing correlation ID")
    schema_version: str = Field(default="2.0.0", description="Contract schema version")


class EventEnvelope(BaseModel):
    """Standard redacted event envelope persisted to immutable audit storage."""

    model_config = ConfigDict(frozen=True)

    event_id: str = Field(..., description="Unique event identifier")
    event_type: str = Field(..., description="Event type name")
    message_id: str = Field(..., description="Associated message identifier")
    conversation_id: str = Field(..., description="Associated conversation identifier")
    correlation_id: str = Field(..., description="Distributed tracing correlation ID")
    participant_ref: str = Field(default="", description="Pseudonymous participant reference")
    attempt: int = Field(default=1, ge=1, description="Processing attempt count")
    occurred_at: str = Field(..., description="ISO 8601 UTC timestamp")
    schema_version: str = Field(default="2.0.0", description="Envelope schema version")
    payload: dict[str, Any] = Field(default_factory=dict, description="Redacted event payload")


class ReplayMetadata(BaseModel):
    """Audit metadata attached when an operator replays a DLQ or historical event."""

    model_config = ConfigDict(frozen=True)

    replayed_at: datetime
    replayed_by: str = Field(..., min_length=1)
    reason: str = Field(..., min_length=1)
    original_event_id: str | None = None


class WorkItemEnvelope(BaseModel):
    """Strongly typed Azure Storage Queue payload replacing untyped inbox dicts."""

    model_config = ConfigDict(frozen=True)

    schema_version: str = Field(default="2.0.0")
    message_id: str = Field(..., min_length=1)
    event_id: str = Field(..., min_length=1)
    provider: str = Field(default="meta_whatsapp")
    provider_message_id: str = Field(..., min_length=1)
    channel: str = Field(default="whatsapp")
    participant_ref: str = Field(..., min_length=1)
    conversation_ref: str = Field(..., min_length=1)
    correlation_id: str = Field(..., min_length=1)
    received_at: datetime
    locale_hint: str = Field(default="ta-IN")
    input: InboundInput
    encrypted_target: EncryptedDeliveryTarget
    stage_1a_verdict: SecurityVerdict
    attempt: int = Field(default=1, ge=1)
    replay_metadata: ReplayMetadata | None = None
