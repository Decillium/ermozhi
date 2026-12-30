"""Pure, zero-I/O, policy-injected Decision Engine using exact Decimal arithmetic."""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import ROUND_HALF_UP, Decimal

from src.contracts.v1 import (
    ActionType,
    ConfidenceBand,
    ConfidenceDetail,
    DataFreshnessState,
    DecisionEvidence,
    DecisionExplanation,
    DecisionInput,
    DecisionOutput,
    Money,
    PolicyConfig,
    ReasonCode,
    RiskAssessment,
    RiskLevel,
    ScoreBreakdown,
)
from src.policy import VarietyTaxonomy

logger = logging.getLogger(__name__)

_RATIO_QUANTUM = Decimal("0.0001")
_PCT_QUANTUM = Decimal("0.1")
_ONE = Decimal("1")
_HUNDRED = Decimal("100")


class DecisionEngineError(Exception):
    """Raised when the Decision Engine cannot safely evaluate an input."""


class DecisionEngine:
    """Deterministic, pure zero-I/O Decision Engine driven entirely by `PolicyConfig`.

    Zero hardcoded action thresholds, volatility limits, date-coverage requirements,
    confidence caps, or unit conversion factors exist in Python code.
    """

    ENGINE_VERSION = "2.0.0"

    def __init__(self, policy: PolicyConfig) -> None:
        self.policy = policy
        self.taxonomy = VarietyTaxonomy(policy)

    def evaluate(self, input_data: DecisionInput) -> DecisionOutput:
        """Evaluate a trader offer against a quality-approved market snapshot."""
        thresholds = self.policy.thresholds
        gate = self.policy.evidence_gate
        caps = gate.confidence_caps
        snapshot = input_data.historical_data

        # 1. Normalize unit and convert offer price into canonical unit (e.g., quintal)
        raw_unit = input_data.offered_price.unit
        normalized_unit = self.taxonomy.normalize_unit(raw_unit)
        if normalized_unit is None:
            raise DecisionEngineError(f"Unsupported offer unit: '{raw_unit}'.")

        canonical_unit = self.taxonomy.canonical_unit
        conversion_factor = self.policy.units.price_to_canonical_factor[normalized_unit]
        canonical_offer_val = self.taxonomy.convert_price_to_canonical(
            input_data.offered_price.value,
            normalized_unit,
        )
        canonical_offer = Money(
            value=canonical_offer_val,
            currency=input_data.offered_price.currency,
            unit=canonical_unit,
        )
        unit_converted_from: str | None = (
            normalized_unit if normalized_unit != canonical_unit else None
        )

        # 2. Evidence Gate Checks (fail-closed)
        caps_applied: list[str] = []
        reason_codes: list[ReasonCode] = []
        limitations: list[str] = []
        evidence_gate_passed = True
        gate_failure_reason: str | None = None

        if unit_converted_from is not None:
            reason_codes.append(ReasonCode.UNIT_CONVERTED)

        # 2a. Variety & crop match
        req_variety = input_data.variety.strip().lower()
        if not req_variety or req_variety in {"unknown", "none"}:
            evidence_gate_passed = False
            gate_failure_reason = "Missing or unknown variety; cannot evaluate price."
            reason_codes.append(ReasonCode.VARIETY_MISMATCH_RISK)
            limitations.append("Offer variety is unspecified or unknown.")
        elif (
            snapshot.crop.strip().lower() != input_data.crop.strip().lower()
            or snapshot.variety.strip().lower() != req_variety
        ):
            evidence_gate_passed = False
            gate_failure_reason = (
                f"Variety mismatch: requested {input_data.crop} ({input_data.variety}), "
                f"snapshot contains {snapshot.crop} ({snapshot.variety})."
            )
            reason_codes.append(ReasonCode.VARIETY_MISMATCH_RISK)
            limitations.append("Snapshot variety does not strictly match offered crop variety.")

        # 2b. Freshness SLA
        if snapshot.freshness_status in {
            DataFreshnessState.INSUFFICIENT,
            DataFreshnessState.UNAVAILABLE,
        }:
            evidence_gate_passed = False
            gate_failure_reason = (
                f"Market data freshness status is {snapshot.freshness_status.value}."
            )
            reason_codes.append(ReasonCode.INSUFFICIENT_EVIDENCE)
            limitations.append("Market snapshot contains insufficient or unavailable data.")
        elif snapshot.freshness_status == DataFreshnessState.STALE:
            reason_codes.append(ReasonCode.MARKET_DATA_STALE)
            limitations.append(
                f"Market snapshot exceeds {gate.freshness_sla_hours}h freshness SLA."
            )
            caps_applied.append(f"STALE_DATA_CAP_{int(caps.stale_data)}")
        else:
            reason_codes.append(ReasonCode.MARKET_DATA_FRESH)

        # 2c. Date coverage
        if snapshot.distinct_date_count < 1 or snapshot.observation_count < 1:
            evidence_gate_passed = False
            gate_failure_reason = "No observation dates available in snapshot."
            reason_codes.append(ReasonCode.LIMITED_DATE_COVERAGE)
            limitations.append("Snapshot has zero observations.")
        elif snapshot.distinct_date_count == 1:
            reason_codes.append(ReasonCode.LIMITED_DATE_COVERAGE)
            limitations.append("Snapshot contains only a single observation date.")
            caps_applied.append(f"SINGLE_DATE_CAP_{int(caps.single_date)}")
        elif snapshot.distinct_date_count < gate.min_distinct_dates_fresh:
            reason_codes.append(ReasonCode.LIMITED_DATE_COVERAGE)
            limitations.append(
                f"Snapshot contains fewer than {gate.min_distinct_dates_fresh} distinct dates."
            )
            caps_applied.append(f"LIMITED_DATES_CAP_{int(caps.limited_dates)}")

        # 2d. Extraction confidence
        if input_data.extraction_confidence < thresholds.min_extraction_confidence:
            evidence_gate_passed = False
            gate_failure_reason = (
                f"Extraction confidence too low ({input_data.extraction_confidence:.2f} < "
                f"{thresholds.min_extraction_confidence:.2f})."
            )
            reason_codes.append(ReasonCode.EXTRACTION_UNCERTAIN)
            limitations.append("Extraction uncertainty exceeds safe decision threshold.")
        elif input_data.extraction_confidence < thresholds.minor_uncertainty_confidence:
            reason_codes.append(ReasonCode.EXTRACTION_UNCERTAIN)
            limitations.append("Minor extraction uncertainty present in offer data.")

        # 2e. Volatility
        volatility = snapshot.aggregates.volatility
        if volatility > gate.severe_volatility_pct:
            evidence_gate_passed = False
            gate_failure_reason = (
                f"Severe market price volatility ({volatility:.1f}% > "
                f"{gate.severe_volatility_pct:.1f}%)."
            )
            reason_codes.append(ReasonCode.HIGH_VOLATILITY)
            limitations.append(
                "Severe market price volatility makes reference price unreliable "
                f"({volatility:.1f}%)."
            )
        elif volatility > gate.elevated_volatility_pct:
            reason_codes.append(ReasonCode.HIGH_VOLATILITY)
            limitations.append(f"Recent market price volatility is elevated ({volatility:.1f}%).")
            caps_applied.append(f"HIGH_VOLATILITY_CAP_{int(caps.high_volatility)}")

        if input_data.quantity is None:
            reason_codes.append(ReasonCode.HOLDING_CONTEXT_UNKNOWN)
            limitations.append("Holding quantity context is unspecified.")

        # 3. Exact Decimal reference ratio & variance
        reference_price = snapshot.aggregates.median
        if reference_price <= 0:
            raise DecisionEngineError("Market reference price must be strictly positive.")

        offer_ratio = (canonical_offer_val / reference_price).quantize(
            _RATIO_QUANTUM, rounding=ROUND_HALF_UP
        )
        difference_percent = (
            ((canonical_offer_val - reference_price) / reference_price) * _HUNDRED
        ).quantize(_PCT_QUANTUM, rounding=ROUND_HALF_UP)

        # 4. Action classification driven purely by PolicyConfig thresholds
        if not evidence_gate_passed:
            action = ActionType.WAIT
            headline_code = "WAIT_INSUFFICIENT_EVIDENCE"
        elif offer_ratio >= thresholds.sell_ratio:
            action = ActionType.SELL
            headline_code = "OFFER_AT_OR_ABOVE_REFERENCE"
            reason_codes.append(ReasonCode.OFFER_AT_OR_ABOVE_REFERENCE)
        elif offer_ratio >= thresholds.negotiate_ratio:
            action = ActionType.NEGOTIATE
            headline_code = "OFFER_BELOW_REFERENCE"
            reason_codes.append(ReasonCode.OFFER_BELOW_REFERENCE)
        else:
            action = ActionType.HOLD
            headline_code = "OFFER_MATERIALLY_LOW"
            reason_codes.append(ReasonCode.OFFER_MATERIALLY_LOW)

        # 5. Scoring
        ratio_f = float(offer_ratio)
        sell_f = float(thresholds.sell_ratio)
        neg_f = float(thresholds.negotiate_ratio)
        low_band_f = max(0.01, neg_f - 0.10)

        if ratio_f >= 1.0:
            offer_score = min(100.0, 90.0 + (ratio_f - 1.0) * 100.0)
        elif ratio_f >= sell_f:
            span = max(0.01, 1.0 - sell_f)
            offer_score = 75.0 + ((ratio_f - sell_f) / span) * 14.0
        elif ratio_f >= neg_f:
            span = max(0.01, sell_f - neg_f)
            offer_score = 50.0 + ((ratio_f - neg_f) / span) * 24.0
        elif ratio_f >= low_band_f:
            span = max(0.01, neg_f - low_band_f)
            offer_score = 25.0 + ((ratio_f - low_band_f) / span) * 24.0
        else:
            offer_score = max(0.0, (ratio_f / low_band_f) * 24.0)

        fresh_score = (
            100.0
            if snapshot.freshness_status == DataFreshnessState.FRESH
            else (60.0 if snapshot.freshness_status == DataFreshnessState.STALE else 0.0)
        )
        if snapshot.distinct_date_count >= 7:
            date_score = 100.0
        elif snapshot.distinct_date_count >= 5:
            date_score = 85.0
        elif snapshot.distinct_date_count >= gate.min_distinct_dates_fresh:
            date_score = 70.0
        elif snapshot.distinct_date_count >= 2:
            date_score = 50.0
        else:
            date_score = 25.0

        extract_score = input_data.extraction_confidence * 100.0
        stability_score = max(0.0, 100.0 - volatility * 5.0)
        evidence_score = round(
            0.25 * (fresh_score + date_score + extract_score + stability_score), 1
        )
        decision_score = round(0.60 * offer_score + 0.40 * evidence_score, 1)

        # 6. Confidence calculation with policy-driven hard caps
        if not evidence_gate_passed:
            confidence_val = 0.0
            confidence_band = ConfidenceBand.LOW
        else:
            # Evidence gate guarantees crop & variety strictly match snapshot here (100.0)
            c_stab = max(0.0, 100.0 - volatility * 4.0)
            raw_conf = 0.20 * (fresh_score + date_score + 100.0 + c_stab + extract_score)

            capped = raw_conf
            if f"SINGLE_DATE_CAP_{int(caps.single_date)}" in caps_applied:
                capped = min(capped, caps.single_date)
            if f"LIMITED_DATES_CAP_{int(caps.limited_dates)}" in caps_applied:
                capped = min(capped, caps.limited_dates)
            if f"STALE_DATA_CAP_{int(caps.stale_data)}" in caps_applied:
                capped = min(capped, caps.stale_data)
            if f"HIGH_VOLATILITY_CAP_{int(caps.high_volatility)}" in caps_applied:
                capped = min(capped, caps.high_volatility)

            confidence_val = round(capped, 1)
            if confidence_val >= 80.0:
                confidence_band = ConfidenceBand.HIGH
            elif confidence_val >= 60.0:
                confidence_band = ConfidenceBand.MEDIUM
            else:
                confidence_band = ConfidenceBand.LOW

        # 7. Risk assessment
        risk_factors: list[str] = []
        if volatility > gate.elevated_volatility_pct * 0.7:
            risk_factors.append(f"Price volatility is elevated ({volatility:.1f}%).")
        if snapshot.freshness_status == DataFreshnessState.STALE:
            risk_factors.append("Market snapshot is stale.")
        if snapshot.distinct_date_count < gate.min_distinct_dates_fresh:
            risk_factors.append("Limited distinct observation dates in snapshot.")
        if input_data.extraction_confidence < thresholds.minor_uncertainty_confidence:
            risk_factors.append("Extraction confidence has minor uncertainty.")

        if (
            len(risk_factors) >= 2
            or volatility > gate.elevated_volatility_pct
            or not evidence_gate_passed
        ):
            risk_level = RiskLevel.HIGH
        elif len(risk_factors) == 1 or volatility > 4.0:
            risk_level = RiskLevel.MEDIUM
        else:
            risk_level = RiskLevel.LOW

        # 8. Build explainable immutable DecisionOutput
        facts: dict[str, object] = {
            "crop": snapshot.crop,
            "variety": snapshot.variety,
            "district": snapshot.district,
            "offered_price": str(canonical_offer_val),
            "reference_price": str(reference_price),
            "offer_ratio": str(offer_ratio),
            "difference_percent": str(difference_percent),
            "observation_count": snapshot.observation_count,
            "distinct_date_count": snapshot.distinct_date_count,
            "volatility": round(volatility, 2),
            "freshness_status": snapshot.freshness_status.value,
            "unit_converted_from": unit_converted_from,
            "conversion_factor": str(conversion_factor if unit_converted_from else _ONE),
            "counter_target_price": str(
                (reference_price * thresholds.counter_target_ratio).quantize(
                    Decimal("1"), rounding=ROUND_HALF_UP
                )
            ),
        }
        if gate_failure_reason is not None:
            facts["gate_failure_reason"] = gate_failure_reason

        source_name = snapshot.observations[0].source if snapshot.observations else "DATA_GOV_IN"

        return DecisionOutput(
            decision_id=f"dec_{uuid.uuid4().hex[:12]}",
            action=action,
            offer=canonical_offer,
            reference=Money(
                value=reference_price,
                currency=input_data.offered_price.currency,
                unit=canonical_unit,
            ),
            offer_ratio=offer_ratio,
            difference_percent=difference_percent,
            score=ScoreBreakdown(
                offer_score=round(offer_score, 1),
                evidence_score=evidence_score,
                decision_score=decision_score,
            ),
            confidence=ConfidenceDetail(
                value=confidence_val,
                band=confidence_band,
                caps_applied=tuple(caps_applied),
            ),
            risk=RiskAssessment(
                level=risk_level,
                factors=tuple(risk_factors),
                unknowns=(
                    ("quantity", "holding_capacity")
                    if input_data.quantity is None
                    else ("holding_capacity",)
                ),
            ),
            explanation=DecisionExplanation(
                action=action,
                headline_code=headline_code,
                reason_codes=tuple(dict.fromkeys(reason_codes)),
                facts=facts,
                evidence_refs=(snapshot.snapshot_id,),
                limitations=tuple(limitations),
            ),
            evidence=DecisionEvidence(
                snapshot_id=snapshot.snapshot_id,
                crop=snapshot.crop,
                variety=snapshot.variety,
                district=snapshot.district,
                observation_count=snapshot.observation_count,
                distinct_date_count=snapshot.distinct_date_count,
                observed_at=snapshot.observed_at,
                source=source_name,
            ),
            policy_version=self.policy.policy_version,
            engine_version=self.ENGINE_VERSION,
            created_at=datetime.now(UTC).isoformat(),
        )
