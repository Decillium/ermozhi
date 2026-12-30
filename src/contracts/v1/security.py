"""Security evaluation contracts shared across Stage 1A and Stage 1B."""

from __future__ import annotations

from enum import StrEnum
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class SecurityRiskLevel(StrEnum):
    """Canonical risk classification levels for both Stage 1A and Stage 1B guards."""

    SAFE = "SAFE"
    MODERATE = "MODERATE"
    HIGH_RISK = "HIGH_RISK"


class SecurityVerdict(BaseModel):
    """Structured security verdict emitted by Stage 1A (deterministic) or Stage 1B (model)."""

    model_config = ConfigDict(frozen=True)

    level: SecurityRiskLevel
    stage: Literal["1A", "1B"] = "1A"
    reason_codes: tuple[str, ...] = Field(default_factory=tuple)
    should_drop_silently: bool = False
    sanitized_text: str | None = None
    input_sha256: str | None = None
