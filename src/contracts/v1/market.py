"""Market observation, aggregate, and snapshot contracts with finite-value guards."""

from __future__ import annotations

import datetime
import math
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class DataFreshnessState(StrEnum):
    """Data freshness states for official market evidence."""

    FRESH = "FRESH"
    STALE = "STALE"
    INSUFFICIENT = "INSUFFICIENT"
    UNAVAILABLE = "UNAVAILABLE"


# Alias retained for readable naming in callers
FreshnessStatus = DataFreshnessState


def _check_finite_positive_decimal(v: Decimal, label: str) -> Decimal:
    if not v.is_finite() or v <= 0:
        raise ValueError(f"{label} must be finite and strictly positive, got: {v}")
    return v


def _check_finite_non_negative_decimal(v: Decimal, label: str) -> Decimal:
    if not v.is_finite() or v < 0:
        raise ValueError(f"{label} must be finite and non-negative, got: {v}")
    return v


class MarketObservation(BaseModel):
    """A single normalized market observation from official mandi sources."""

    model_config = ConfigDict(frozen=True)

    date: str = Field(..., description="Observation / arrival date in YYYY-MM-DD format")
    modal_price: Decimal = Field(..., description="Reported modal price per quintal")
    min_price: Decimal | None = Field(default=None, description="Reported minimum price")
    max_price: Decimal | None = Field(default=None, description="Reported maximum price")
    market: str | None = Field(default=None, description="Market / APMC mandi name")
    source: str = Field(default="DATA_GOV_IN", description="Data source identifier")

    @field_validator("date")
    @classmethod
    def validate_date_format(cls, v: str) -> str:
        try:
            datetime.date.fromisoformat(v)
        except ValueError as exc:
            raise ValueError(f"Date must follow valid YYYY-MM-DD format, got '{v}'") from exc
        if len(v) != 10:
            raise ValueError(f"Date must follow valid YYYY-MM-DD format, got '{v}'")
        return v

    @field_validator("modal_price")
    @classmethod
    def validate_modal_price(cls, v: Decimal) -> Decimal:
        return _check_finite_positive_decimal(v, "modal_price")

    @field_validator("min_price", "max_price")
    @classmethod
    def validate_optional_prices(cls, v: Decimal | None) -> Decimal | None:
        if v is None:
            return None
        return _check_finite_positive_decimal(v, "price")

    @model_validator(mode="after")
    def validate_price_ordering(self) -> MarketObservation:
        if self.min_price is not None and self.min_price > self.modal_price:
            raise ValueError(
                f"min_price ({self.min_price}) cannot exceed modal_price ({self.modal_price})."
            )
        if self.max_price is not None and self.max_price < self.modal_price:
            raise ValueError(
                f"max_price ({self.max_price}) cannot be below modal_price ({self.modal_price})."
            )
        return self


class MarketAggregates(BaseModel):
    """Precomputed statistical aggregates for a market snapshot window."""

    model_config = ConfigDict(frozen=True)

    median: Decimal = Field(..., description="Median modal price")
    mean: Decimal = Field(..., description="Mean modal price")
    min: Decimal = Field(..., description="Minimum modal price in window")
    max: Decimal = Field(..., description="Maximum modal price in window")
    volatility: float = Field(..., ge=0.0, description="CV: (stdev / mean) * 100")
    trend: str | None = Field(default=None, description="RISING, FALLING, or STABLE")

    @field_validator("median", "mean", "min", "max")
    @classmethod
    def validate_finite_non_negative(cls, v: Decimal) -> Decimal:
        return _check_finite_non_negative_decimal(v, "aggregate price")

    @field_validator("volatility")
    @classmethod
    def validate_finite_volatility(cls, v: float) -> float:
        if not math.isfinite(v) or v < 0:
            raise ValueError(f"volatility must be finite and non-negative, got: {v}")
        return v


class MarketDataSnapshot(BaseModel):
    """Immutable, quality-approved rolling window of official mandi evidence."""

    model_config = ConfigDict(frozen=True)

    snapshot_id: str = Field(..., min_length=1)
    crop: str = Field(default="Turmeric")
    variety: str = Field(default="Finger")
    district: str = Field(default="Erode")
    market: str | None = Field(default=None)
    observations: tuple[MarketObservation, ...] = Field(default_factory=tuple)
    aggregates: MarketAggregates
    observation_count: int = Field(..., ge=0)
    distinct_date_count: int = Field(..., ge=0)
    observed_at: str = Field(default="", description="Latest observation date (YYYY-MM-DD or '')")
    retrieved_at: str = Field(default="", description="ISO 8601 retrieval/build timestamp")
    freshness_status: DataFreshnessState = Field(default=DataFreshnessState.FRESH)
    quality_status: str = Field(default="APPROVED")


# Alias retained for readability
MarketSnapshot = MarketDataSnapshot
