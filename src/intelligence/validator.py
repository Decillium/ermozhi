"""Deterministic post-validator for Stage 1B LLM extraction dictionaries."""

from __future__ import annotations

import re
from decimal import Decimal, InvalidOperation
from typing import Any

from src.contracts.v1 import (
    ExtractionIntent,
    IntelligenceOutput,
    PolicyConfig,
    SecurityRiskLevel,
)
from src.policy import VarietyTaxonomy

# Matches optional currency prefix (₹, Rs, Rs., INR) + digits/commas + optional single decimal part
_STRICT_PRICE_RE: re.Pattern[str] = re.compile(
    r"^(?:(?:₹|rs\.?|inr)\s*)?(\d{1,3}(?:,\d{2,3})*|\d+)(?:\.(\d{1,2}))?$",
    re.IGNORECASE,
)


def parse_strict_price(raw_price: Any) -> Decimal | None:
    """Parse a single strictly positive finite `Decimal` price (rejects ranges, NaN, Inf, <=0)."""
    if raw_price is None or isinstance(raw_price, bool):
        return None
    if isinstance(raw_price, Decimal):
        if raw_price.is_finite() and raw_price > 0:
            return raw_price.quantize(Decimal("0.01"))
        return None

    text = str(raw_price).strip()
    if not text:
        return None
    # Reject explicit negative, range, or scientific/non-finite strings immediately
    match = _STRICT_PRICE_RE.fullmatch(text)
    if match is None:
        return None

    integer_part = match.group(1).replace(",", "")
    frac_part = match.group(2)
    normalized = f"{integer_part}.{frac_part}" if frac_part is not None else integer_part

    try:
        value = Decimal(normalized)
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value.quantize(Decimal("0.01"))


def _parse_positive_quantity(raw_qty: Any) -> Decimal | None:
    if raw_qty is None or isinstance(raw_qty, bool):
        return None
    try:
        value = Decimal(str(raw_qty).strip().replace(",", ""))
    except InvalidOperation:
        return None
    if not value.is_finite() or value <= 0:
        return None
    return value.quantize(Decimal("0.01"))


def _parse_confidence(raw_conf: Any, default: float = 0.85) -> float:
    if raw_conf is None or isinstance(raw_conf, bool):
        return default
    try:
        val = float(raw_conf)
    except (TypeError, ValueError):
        return 0.0
    if not (0.0 <= val <= 1.0):
        return max(0.0, min(1.0, val)) if val == val else 0.0  # handle NaN -> 0.0
    return val


def _parse_security_level(raw_level: Any) -> tuple[SecurityRiskLevel, bool]:
    """Return `(level, was_valid)`; fails closed to `MODERATE` if missing/invalid."""
    if not isinstance(raw_level, str):
        return SecurityRiskLevel.MODERATE, False
    normalized = raw_level.strip().upper()
    try:
        return SecurityRiskLevel(normalized), True
    except ValueError:
        return SecurityRiskLevel.MODERATE, False


class DeterministicValidator:
    """Post-validates raw model extraction dicts against `PolicyConfig` & `VarietyTaxonomy`."""

    def __init__(self, policy: PolicyConfig) -> None:
        self.policy = policy
        self.taxonomy = VarietyTaxonomy(policy)

    def normalize_variety(self, raw_variety: str | None) -> str | None:
        """Delegate variety mapping to the single-source word-boundary taxonomy."""
        return self.taxonomy.normalize_variety(raw_variety)

    def validate(
        self,
        raw_data: dict[str, Any],
        *,
        raw_metadata: dict[str, Any] | None = None,
    ) -> IntelligenceOutput:
        """Validate and convert raw Stage 1B dict into immutable `IntelligenceOutput`."""
        security_level, security_valid = _parse_security_level(
            raw_data.get("security_classification")
        )
        security_reason_raw = raw_data.get("security_reason")
        security_reason = (
            str(security_reason_raw).strip()[:64] if security_reason_raw is not None else None
        )
        if not security_valid:
            security_reason = "INVALID_OR_MISSING_SECURITY_TAG"

        raw_crop = raw_data.get("crop")
        crop_str = str(raw_crop).strip() if raw_crop is not None else ""
        if not crop_str:
            crop: str | None = None
        elif "turmeric" in crop_str.lower() or "மஞ்சள்" in crop_str:
            crop = self.policy.scope.crop
        else:
            crop = crop_str.title()

        raw_var = raw_data.get("variety")
        canonical_variety = self.taxonomy.normalize_variety(
            str(raw_var) if raw_var is not None else None
        )

        # Explicitly check `is not None` so falsy `0` is never skipped
        raw_price: Any = None
        for key in ("offered_price", "offered_price_per_quintal", "price"):
            if key in raw_data and raw_data[key] is not None:
                raw_price = raw_data[key]
                break
        price = parse_strict_price(raw_price)

        raw_qty: Any = None
        for key in ("quantity", "quantity_quintals"):
            if key in raw_data and raw_data[key] is not None:
                raw_qty = raw_data[key]
                break
        quantity = _parse_positive_quantity(raw_qty)

        raw_unit = raw_data.get("unit")
        unit_invalid = False
        if raw_unit is None or not str(raw_unit).strip():
            unit: str | None = self.taxonomy.canonical_unit
        else:
            normalized_unit = self.taxonomy.normalize_unit(str(raw_unit))
            if normalized_unit is None:
                unit = None
                unit_invalid = True
            else:
                unit = normalized_unit

        raw_loc = raw_data.get("location")
        location = (
            str(raw_loc).strip()
            if raw_loc is not None and str(raw_loc).strip()
            else self.policy.scope.district
        )

        # Parse intent preserving UNSUPPORTED strictly
        raw_intent_str = str(raw_data.get("intent") or "").strip().upper()
        if raw_intent_str == ExtractionIntent.UNSUPPORTED.value:
            intent = ExtractionIntent.UNSUPPORTED
        elif raw_intent_str == ExtractionIntent.CLARIFICATION_NEEDED.value:
            intent = ExtractionIntent.CLARIFICATION_NEEDED
        elif raw_intent_str == ExtractionIntent.PRICE_EVALUATION.value:
            intent = ExtractionIntent.PRICE_EVALUATION
        else:
            intent = ExtractionIntent.CLARIFICATION_NEEDED

        missing: list[str] = []
        if intent != ExtractionIntent.UNSUPPORTED:
            if not canonical_variety:
                missing.append("variety")
            if price is None:
                missing.append("offered_price")
            if unit_invalid:
                missing.append("unit")

        confidence = _parse_confidence(raw_data.get("confidence"), default=0.85)

        # Fail closed when security tag is missing/invalid
        if not security_valid:
            intent = ExtractionIntent.CLARIFICATION_NEEDED
            confidence = min(confidence, 0.50)
        elif intent == ExtractionIntent.PRICE_EVALUATION and missing:
            intent = ExtractionIntent.CLARIFICATION_NEEDED
            confidence = min(confidence, 0.50 if len(missing) == 1 else 0.30)

        return IntelligenceOutput(
            crop=crop,
            variety=canonical_variety,
            offered_price=price,
            unit=unit,
            quantity=quantity,
            location=location,
            confidence=confidence,
            intent=intent,
            missing_fields=tuple(missing),
            security_classification=security_level,
            security_reason=security_reason,
            raw_extraction=raw_metadata,
        )
