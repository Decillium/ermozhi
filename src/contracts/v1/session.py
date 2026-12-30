"""Multi-turn 15-minute clarification session contracts."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class DraftExtraction(BaseModel):
    """Partial trade parameters captured during a clarification exchange."""

    model_config = ConfigDict(frozen=True)

    crop: str | None = None
    variety: str | None = None
    offered_price: Decimal | None = None
    unit: str | None = None
    quantity: Decimal | None = None
    location: str | None = None

    @field_validator("offered_price", "quantity")
    @classmethod
    def validate_positive_finite_optional(cls, v: Decimal | None) -> Decimal | None:
        if v is None:
            return None
        if not v.is_finite() or v <= 0:
            raise ValueError(f"Draft numeric value must be finite and strictly positive, got: {v}")
        return v


class ClarificationSession(BaseModel):
    """Azure Table Storage session entity for 15-minute multi-turn clarification."""

    model_config = ConfigDict(frozen=True)

    session_id: str = Field(..., min_length=1)
    participant_ref: str = Field(..., min_length=1)
    draft: DraftExtraction = Field(default_factory=DraftExtraction)
    missing_fields: tuple[str, ...] = Field(default_factory=tuple)
    turn_count: int = Field(default=1, ge=1)
    locale_hint: str = Field(default="ta-IN")
    created_at: datetime
    updated_at: datetime
    expires_at: datetime

    def is_expired(self, *, now: datetime) -> bool:
        """Return True when the session TTL has elapsed."""
        return now >= self.expires_at
