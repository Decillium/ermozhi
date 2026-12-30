"""Localization and voice synthesis contracts (Meta Media API — no SAS URLs)."""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class FallbackStatus(StrEnum):
    """Fallback / rendering mode of the Language Layer."""

    NONE = "NONE"
    TEXT_ONLY = "TEXT_ONLY"
    CLARIFICATION = "CLARIFICATION"
    SECURITY_REFUSAL = "SECURITY_REFUSAL"


class LanguageInput(BaseModel):
    """Input payload dispatched to the Language Layer."""

    model_config = ConfigDict(frozen=True)

    message_id: str = Field(..., min_length=1)
    channel: str = Field(default="whatsapp")
    kind: str = Field(default="voice", description="'voice' or 'text'")
    locale_hint: str = Field(default="ta-IN")
    user_language_preference: str | None = Field(default="ta-IN")
    context_ref: str | None = Field(default=None)
    deadline_at: str | None = Field(default=None)
    contract_version: str = Field(default="2.0.0")


class LanguageOutput(BaseModel):
    """Localized output produced by the Language Layer (in-memory audio bytes, no SAS URL)."""

    model_config = ConfigDict(frozen=True)

    message_id: str = Field(..., min_length=1)
    locale: str = Field(default="ta-IN")
    text_content: str = Field(..., min_length=1)
    audio_media_id: str | None = Field(
        default=None, description="Meta Media API ID returned after upload"
    )
    media_content_type: str | None = Field(default=None)
    media_duration_seconds: float | None = Field(default=None, ge=0.0)
    fallback_status: FallbackStatus = Field(default=FallbackStatus.NONE)
    template_id: str | None = Field(default=None)
    source_disclosure: str | None = Field(default=None)
    contract_version: str = Field(default="2.0.0")
