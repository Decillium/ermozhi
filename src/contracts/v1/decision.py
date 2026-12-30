"""Strict, strongly typed Decision Engine contracts (no legacy hacks or ConfidenceStr)."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from src.contracts.v1.common import Money, Quantity
from src.contracts.v1.market import MarketDataSnapshot


class ActionType(StrEnum):
    """Canonical action recommendations emitted by the Decision Engine."""

    SELL = "SELL"
    NEGOTIATE = "NEGOTIATE"
    HOLD = "HOLD"
    WAIT = "WAIT"


# Clean alias retained for semantic clarity
DecisionAction = ActionType


class RiskLevel(StrEnum):
    """Risk classification levels."""

    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class ConfidenceBand(StrEnum):
    """Confidence rating bands."""

    HIGH = "HIGH"
    MEDIUM = "MEDIUM"
    LOW = "LOW"


class ReasonCode(StrEnum):
    """Standardized machine-readable explanation reason codes."""

    OFFER_AT_OR_ABOVE_REFERENCE = "OFFER_AT_OR_ABOVE_REFERENCE"
    OFFER_BELOW_REFERENCE = "OFFER_BELOW_REFERENCE"
    OFFER_MATERIALLY_LOW = "OFFER_MATERIALLY_LOW"
    MARKET_DATA_FRESH = "MARKET_DATA_FRESH"
    MARKET_DATA_STALE = "MARKET_DATA_STALE"
    HIGH_VOLATILITY = "HIGH_VOLATILITY"
    LIMITED_DATE_COVERAGE = "LIMITED_DATE_COVERAGE"
    VARIETY_MISMATCH_RISK = "VARIETY_MISMATCH_RISK"
    EXTRACTION_UNCERTAIN = "EXTRACTION_UNCERTAIN"
    HOLDING_CONTEXT_UNKNOWN = "HOLDING_CONTEXT_UNKNOWN"
    INSUFFICIENT_EVIDENCE = "INSUFFICIENT_EVIDENCE"
    UNIT_CONVERTED = "UNIT_CONVERTED"


class ConfidenceDetail(BaseModel):
    """Structured confidence score replacing legacy `ConfidenceStr`."""

    model_config = ConfigDict(frozen=True)

    value: float = Field(..., ge=0.0, le=100.0)
    band: ConfidenceBand
    caps_applied: tuple[str, ...] = Field(default_factory=tuple)


class ScoreBreakdown(BaseModel):
    """Component score breakdown for offer quality and market evidence."""

    model_config = ConfigDict(frozen=True)

    offer_score: float = Field(..., ge=0.0, le=100.0)
    evidence_score: float = Field(..., ge=0.0, le=100.0)
    decision_score: float = Field(..., ge=0.0, le=100.0)


class RiskAssessment(BaseModel):
    """Structured decision risk classification."""

    model_config = ConfigDict(frozen=True)

    level: RiskLevel
    factors: tuple[str, ...] = Field(default_factory=tuple)
    unknowns: tuple[str, ...] = Field(default_factory=tuple)


class DecisionEvidence(BaseModel):
    """Immutable provenance metadata linking a decision to its market snapshot."""

    model_config = ConfigDict(frozen=True)

    snapshot_id: str
    crop: str
    variety: str
    district: str
    observation_count: int = Field(..., ge=0)
    distinct_date_count: int = Field(..., ge=0)
    observed_at: str
    source: str = Field(default="DATA_GOV_IN")


class DecisionExplanation(BaseModel):
    """Structured explainability facts and reason codes for template rendering."""

    model_config = ConfigDict(frozen=True)

    action: ActionType
    headline_code: str
    reason_codes: tuple[ReasonCode, ...] = Field(default_factory=tuple)
    facts: dict[str, Any] = Field(default_factory=dict)
    evidence_refs: tuple[str, ...] = Field(default_factory=tuple)
    limitations: tuple[str, ...] = Field(default_factory=tuple)


class DecisionInput(BaseModel):
    """Input contract for the pure, zero-IO Decision Engine."""

    model_config = ConfigDict(frozen=True)

    request_id: str = Field(..., min_length=1)
    crop: str = Field(default="Turmeric")
    variety: str = Field(..., min_length=1)
    district: str = Field(default="Erode")
    market: str | None = Field(default=None)
    offered_price: Money
    quantity: Quantity | None = Field(default=None)
    historical_data: MarketDataSnapshot
    extraction_confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    policy_version: str = Field(default="1.0.0")
    engine_version: str = Field(default="2.0.0")


class DecisionOutput(BaseModel):
    """Canonical immutable Decision Engine output with exact Decimal money values."""

    model_config = ConfigDict(frozen=True)

    decision_id: str = Field(..., min_length=1)
    action: ActionType
    offer: Money
    reference: Money
    offer_ratio: Decimal
    difference_percent: Decimal
    score: ScoreBreakdown
    confidence: ConfidenceDetail
    risk: RiskAssessment
    explanation: DecisionExplanation
    evidence: DecisionEvidence
    policy_version: str = Field(default="1.0.0")
    engine_version: str = Field(default="2.0.0")
    created_at: str
