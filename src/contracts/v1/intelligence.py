"""Intelligence extraction contracts including embedded Stage 1B security tag."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from src.contracts.v1.common import ALLOWED_UNITS
from src.contracts.v1.security import SecurityRiskLevel


class ExtractionIntent(StrEnum):
    """Farmer intent identified by the Intelligence Layer."""

    PRICE_EVALUATION = "PRICE_EVALUATION"
    CLARIFICATION_NEEDED = "CLARIFICATION_NEEDED"
    UNSUPPORTED = "UNSUPPORTED"


class IntelligenceInput(BaseModel):
    """Input payload dispatched to the Intelligence Layer for entity extraction."""

    model_config = ConfigDict(frozen=True)

    message_id: str = Field(..., description="Unique message identifier")
    kind: str = Field(..., description="'text' or 'audio'")
    text: str | None = Field(default=None, description="Sanitized farmer text if text kind")
    media_id: str | None = Field(default=None, description="Meta media ID if audio kind")
    media_ref: str | None = Field(default=None, description="Optional storage ref to audio")
    media_content_type: str | None = Field(default=None, description="MIME type of audio asset")
    locale_hint: str = Field(default="ta-IN", description="Expected farmer locale")
    correlation_id: str = Field(..., description="Correlation ID for distributed tracing")
    deadline_at: str | None = Field(default=None, description="ISO 8601 deadline timestamp")


class IntelligenceOutput(BaseModel):
    """Structured extraction result emitted by Stage 1B (single-call Gemini + validator)."""

    model_config = ConfigDict(frozen=True)

    crop: str | None = Field(default=None, description="Extracted canonical crop name")
    variety: str | None = Field(default=None, description="Extracted canonical variety name")
    offered_price: Decimal | None = Field(default=None, description="Offered price value")
    unit: str | None = Field(default="quintal", description="Unit of measurement")
    quantity: Decimal | None = Field(default=None, description="Optional quantity offered")
    location: str | None = Field(default=None, description="Extracted market or district")
    confidence: float = Field(..., ge=0.0, le=1.0, description="Extraction confidence (0.0-1.0)")
    intent: ExtractionIntent = Field(
        default=ExtractionIntent.PRICE_EVALUATION, description="Classified farmer intent"
    )
    missing_fields: tuple[str, ...] = Field(
        default_factory=tuple, description="Required fields missing from extraction"
    )
    security_classification: SecurityRiskLevel = Field(
        ..., description="Mandatory Stage 1B safety verdict embedded in single LLM call"
    )
    security_reason: str | None = Field(
        default=None, description="Short machine-readable Stage 1B security reason code"
    )
    raw_extraction: dict[str, Any] | None = Field(
        default=None, description="Redacted extraction metadata for audit"
    )

    @field_validator("offered_price", "quantity")
    @classmethod
    def validate_positive_finite(cls, v: Decimal | None) -> Decimal | None:
        if v is None:
            return None
        if not v.is_finite() or v <= 0:
            raise ValueError(f"Numeric extraction field must be finite and > 0, got: {v}")
        return v

    @field_validator("unit")
    @classmethod
    def validate_known_unit(cls, v: str | None) -> str | None:
        if v is None:
            return None
        normalized = v.strip().lower()
        if normalized not in ALLOWED_UNITS:
            raise ValueError(f"Unsupported unit: '{v}'. Must be one of {sorted(ALLOWED_UNITS)}")
        return normalized

    @model_validator(mode="after")
    def validate_intent_and_missing_fields(self) -> IntelligenceOutput:
        """Fail closed on incomplete PRICE_EVALUATION while preserving UNSUPPORTED intent."""
        if self.intent != ExtractionIntent.PRICE_EVALUATION:
            return self

        missing = list(self.missing_fields)
        if not self.variety and "variety" not in missing:
            missing.append("variety")
        if self.offered_price is None and "offered_price" not in missing:
            missing.append("offered_price")

        if missing:
            object.__setattr__(self, "intent", ExtractionIntent.CLARIFICATION_NEEDED)
            object.__setattr__(self, "missing_fields", tuple(missing))
        return self
