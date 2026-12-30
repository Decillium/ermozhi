"""Externalized YAML policy configuration contracts (OCP)."""

from __future__ import annotations

from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def _check_positive_finite_decimal(value: Decimal, label: str) -> Decimal:
    if not value.is_finite() or value <= 0:
        raise ValueError(f"{label} must be finite and strictly positive, got: {value}")
    return value


class ScopeConfig(BaseModel):
    """Target commodity and market scope for a policy file."""

    model_config = ConfigDict(frozen=True)

    crop: str = Field(..., min_length=1)
    state: str = Field(..., min_length=1)
    district: str = Field(..., min_length=1)
    source_resource_id: str = Field(..., min_length=1)


class ThresholdPolicy(BaseModel):
    """Action classification ratios and extraction confidence thresholds."""

    model_config = ConfigDict(frozen=True)

    sell_ratio: Decimal
    negotiate_ratio: Decimal
    counter_target_ratio: Decimal = Decimal("0.95")
    min_extraction_confidence: float = Field(..., ge=0.0, le=1.0)
    minor_uncertainty_confidence: float = Field(..., ge=0.0, le=1.0)

    @field_validator("sell_ratio", "negotiate_ratio", "counter_target_ratio")
    @classmethod
    def validate_ratio_finite(cls, v: Decimal) -> Decimal:
        return _check_positive_finite_decimal(v, "ratio")

    @model_validator(mode="after")
    def validate_ratio_ordering(self) -> ThresholdPolicy:
        if not (Decimal("0") < self.negotiate_ratio < self.sell_ratio <= Decimal("1")):
            raise ValueError(
                f"Expected 0 < negotiate_ratio < sell_ratio <= 1, "
                f"got negotiate_ratio={self.negotiate_ratio}, sell_ratio={self.sell_ratio}."
            )
        if not (Decimal("0") < self.counter_target_ratio <= Decimal("1.5")):
            raise ValueError(f"counter_target_ratio out of bounds: {self.counter_target_ratio}")
        if self.min_extraction_confidence > self.minor_uncertainty_confidence:
            raise ValueError("min_extraction_confidence must be <= minor_uncertainty_confidence.")
        return self


class ConfidenceCapsConfig(BaseModel):
    """Hard confidence percentage caps applied on degraded evidence conditions."""

    model_config = ConfigDict(frozen=True)

    single_date: float = Field(..., ge=0.0, le=100.0)
    limited_dates: float = Field(..., ge=0.0, le=100.0)
    stale_data: float = Field(..., ge=0.0, le=100.0)
    high_volatility: float = Field(..., ge=0.0, le=100.0)


class EvidenceGateConfig(BaseModel):
    """Freshness SLA, date coverage, volatility bounds, and confidence caps."""

    model_config = ConfigDict(frozen=True)

    freshness_sla_hours: int = Field(..., ge=1)
    min_distinct_dates_fresh: int = Field(..., ge=1)
    rolling_window_days: int = Field(..., ge=1)
    elevated_volatility_pct: float = Field(..., ge=0.0)
    severe_volatility_pct: float = Field(..., ge=0.0)
    confidence_caps: ConfidenceCapsConfig

    @model_validator(mode="after")
    def validate_volatility_order(self) -> EvidenceGateConfig:
        if self.elevated_volatility_pct > self.severe_volatility_pct:
            raise ValueError("elevated_volatility_pct must be <= severe_volatility_pct.")
        return self


class UnitConversionConfig(BaseModel):
    """Canonical unit conversion factors (Decimal) and multilingual aliases."""

    model_config = ConfigDict(frozen=True)

    canonical_unit: str = Field(..., min_length=1)
    price_to_canonical_factor: dict[str, Decimal]
    quantity_to_canonical_factor: dict[str, Decimal]
    aliases: dict[str, str] = Field(default_factory=dict)

    @field_validator("price_to_canonical_factor", "quantity_to_canonical_factor")
    @classmethod
    def validate_positive_factors(cls, mapping: dict[str, Decimal]) -> dict[str, Decimal]:
        if not mapping:
            raise ValueError("Unit conversion factor map must not be empty.")
        normalized: dict[str, Decimal] = {}
        for unit, factor in mapping.items():
            key = unit.strip().lower()
            normalized[key] = _check_positive_finite_decimal(factor, f"factor[{unit}]")
        return normalized

    @model_validator(mode="after")
    def validate_canonical_present(self) -> UnitConversionConfig:
        canon = self.canonical_unit.strip().lower()
        if canon not in self.price_to_canonical_factor:
            raise ValueError(f"Canonical unit '{canon}' missing from price_to_canonical_factor.")
        if canon not in self.quantity_to_canonical_factor:
            raise ValueError(f"Canonical unit '{canon}' missing from quantity_to_canonical_factor.")
        for alias, target in self.aliases.items():
            if target.strip().lower() not in self.price_to_canonical_factor:
                raise ValueError(f"Unit alias '{alias}' targets unknown unit '{target}'.")
        return self


class VarietyConfig(BaseModel):
    """Localized display names and synonym list for a canonical crop variety."""

    model_config = ConfigDict(frozen=True)

    display_name_en: str = Field(..., min_length=1)
    display_name_ta: str = Field(..., min_length=1)
    synonyms: tuple[str, ...] = Field(..., min_length=1)


class SessionPolicy(BaseModel):
    """Clarification session lifetime and turn limits."""

    model_config = ConfigDict(frozen=True)

    clarification_ttl_minutes: int = Field(default=15, ge=1, le=120)
    max_turns: int = Field(default=3, ge=1, le=10)


class SecurityPolicy(BaseModel):
    """Input length and audio payload caps configured per policy."""

    model_config = ConfigDict(frozen=True)

    max_text_chars: int = Field(default=2000, ge=50)
    soft_text_chars: int = Field(default=500, ge=50)
    max_audio_bytes: int = Field(default=16_777_216, ge=1024)
    max_audio_duration_seconds: int = Field(default=120, ge=5)

    @model_validator(mode="after")
    def validate_lengths(self) -> SecurityPolicy:
        if self.soft_text_chars > self.max_text_chars:
            raise ValueError("soft_text_chars must be <= max_text_chars.")
        return self


class PolicyConfig(BaseModel):
    """Top-level validated policy bundle loaded from `config/policies/*.yaml`."""

    model_config = ConfigDict(frozen=True)

    policy_id: str = Field(..., min_length=1)
    policy_version: str = Field(..., min_length=1)
    default_locale: str = Field(default="ta-IN")
    scope: ScopeConfig
    thresholds: ThresholdPolicy
    evidence_gate: EvidenceGateConfig
    units: UnitConversionConfig
    varieties: dict[str, VarietyConfig]
    session: SessionPolicy = Field(default_factory=SessionPolicy)
    security: SecurityPolicy = Field(default_factory=SecurityPolicy)

    @model_validator(mode="after")
    def validate_varieties_non_empty(self) -> PolicyConfig:
        if not self.varieties:
            raise ValueError("Policy must define at least one variety.")
        return self
