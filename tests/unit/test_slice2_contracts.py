"""Unit tests for canonical v2-aligned contracts in `src.contracts.v1`."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from pydantic import ValidationError

from src.contracts.v1 import (
    ActionType,
    ClarificationSession,
    ConfidenceBand,
    ConfidenceDetail,
    DecisionEvidence,
    DecisionExplanation,
    DecisionOutput,
    DeliveryTarget,
    DraftExtraction,
    EncryptedDeliveryTarget,
    ExtractionIntent,
    InboundInput,
    IntelligenceOutput,
    LanguageOutput,
    MarketAggregates,
    MarketObservation,
    Money,
    Quantity,
    ReasonCode,
    RiskAssessment,
    RiskLevel,
    ScoreBreakdown,
    SecurityRiskLevel,
    SecurityVerdict,
    WorkItemEnvelope,
)


def test_delivery_target_bsuid_and_phone_validation() -> None:
    bsuid = DeliveryTarget(kind="bsuid", value="IN.40731866125599102847")
    assert bsuid.kind == "bsuid"
    phone = DeliveryTarget(kind="phone", value="919876543210")
    assert phone.kind == "phone"

    with pytest.raises(ValidationError, match="Invalid Meta BSUID"):
        DeliveryTarget(kind="bsuid", value="919876543210")
    with pytest.raises(ValidationError, match="Invalid E.164"):
        DeliveryTarget(kind="phone", value="+919876543210")
    with pytest.raises(ValidationError, match="Invalid E.164"):
        DeliveryTarget(kind="phone", value="0123456")


def test_money_and_quantity_reject_non_finite_and_non_positive() -> None:
    m = Money(value=Decimal("14250.50"), currency="inr", unit="Quintal")
    assert m.currency == "INR"
    assert m.unit == "quintal"
    assert m.value == Decimal("14250.50")

    for bad in (Decimal("0"), Decimal("-10"), Decimal("NaN"), Decimal("Infinity")):
        with pytest.raises(ValidationError):
            Money(value=bad)
        with pytest.raises(ValidationError):
            Quantity(value=bad)


def test_decision_output_clean_json_round_trip_no_confidence_str() -> None:
    output = DecisionOutput(
        decision_id="dec_v2_001",
        action=ActionType.NEGOTIATE,
        offer=Money(value=Decimal("12500.00")),
        reference=Money(value=Decimal("14500.00")),
        offer_ratio=Decimal("0.8621"),
        difference_percent=Decimal("-13.8"),
        score=ScoreBreakdown(offer_score=64.9, evidence_score=92.5, decision_score=75.9),
        confidence=ConfidenceDetail(
            value=88.5,
            band=ConfidenceBand.HIGH,
            caps_applied=("STALE_DATA_CAP_65",),
        ),
        risk=RiskAssessment(
            level=RiskLevel.MEDIUM,
            factors=("Market snapshot is stale.",),
            unknowns=("holding_capacity",),
        ),
        explanation=DecisionExplanation(
            action=ActionType.NEGOTIATE,
            headline_code="OFFER_BELOW_REFERENCE",
            reason_codes=(ReasonCode.OFFER_BELOW_REFERENCE, ReasonCode.MARKET_DATA_STALE),
            facts={"crop": "Turmeric", "variety": "Finger", "district": "Erode"},
            evidence_refs=("snap_001",),
            limitations=("Snapshot older than 72h.",),
        ),
        evidence=DecisionEvidence(
            snapshot_id="snap_001",
            crop="Turmeric",
            variety="Finger",
            district="Erode",
            observation_count=5,
            distinct_date_count=4,
            observed_at="2026-12-20",
        ),
        created_at="2026-12-24T00:00:00Z",
    )

    raw_json = output.model_dump_json()
    parsed = json.loads(raw_json)
    assert parsed["confidence"] == {
        "value": 88.5,
        "band": "HIGH",
        "caps_applied": ["STALE_DATA_CAP_65"],
    }
    assert "decision" not in parsed
    assert "offer_price" not in parsed
    assert "reference_price" not in parsed
    assert "difference_pct" not in parsed
    assert "reason" not in parsed

    reloaded = DecisionOutput.model_validate_json(raw_json)
    assert reloaded == output


def test_intelligence_output_mandatory_security_and_preserves_unsupported() -> None:
    # Missing security_classification must fail
    with pytest.raises(ValidationError):
        IntelligenceOutput(  # type: ignore[call-arg]
            crop="Turmeric",
            variety="Finger",
            offered_price=Decimal("14000"),
            confidence=0.9,
        )

    # UNSUPPORTED intent must NOT be rewritten to CLARIFICATION_NEEDED
    unsupported = IntelligenceOutput(
        crop=None,
        variety=None,
        offered_price=None,
        confidence=0.95,
        intent=ExtractionIntent.UNSUPPORTED,
        security_classification=SecurityRiskLevel.SAFE,
        security_reason="NONE",
    )
    assert unsupported.intent == ExtractionIntent.UNSUPPORTED
    assert unsupported.missing_fields == ()

    # Incomplete PRICE_EVALUATION still fails closed to CLARIFICATION_NEEDED
    incomplete = IntelligenceOutput(
        crop="Turmeric",
        variety=None,
        offered_price=Decimal("14000"),
        confidence=0.9,
        intent=ExtractionIntent.PRICE_EVALUATION,
        security_classification=SecurityRiskLevel.SAFE,
    )
    assert incomplete.intent == ExtractionIntent.CLARIFICATION_NEEDED
    assert incomplete.missing_fields == ("variety",)


def test_market_observation_and_aggregates_reject_nan_and_bad_order() -> None:
    with pytest.raises(ValidationError, match="min_price"):
        MarketObservation(
            date="2026-12-20",
            modal_price=Decimal("14000"),
            min_price=Decimal("15000"),
        )
    with pytest.raises(ValidationError, match="max_price"):
        MarketObservation(
            date="2026-12-20",
            modal_price=Decimal("14000"),
            max_price=Decimal("13000"),
        )
    with pytest.raises(ValidationError):
        MarketObservation(date="2026-02-31", modal_price=Decimal("14000"))
    with pytest.raises(ValidationError):
        MarketAggregates(
            median=Decimal("14000"),
            mean=Decimal("14000"),
            min=Decimal("13500"),
            max=Decimal("14500"),
            volatility=float("nan"),
        )


def test_work_item_envelope_and_clarification_session_round_trip() -> None:
    now = datetime.now(UTC)
    envelope = WorkItemEnvelope(
        message_id="msg_123",
        event_id="evt_456",
        provider_message_id="wamid.abc",
        participant_ref="a" * 32,
        conversation_ref=f"conv_{'a' * 32}",
        correlation_id="corr_789",
        received_at=now,
        input=InboundInput(kind="audio", media_id="media_999", media_content_type="audio/ogg"),
        encrypted_target=EncryptedDeliveryTarget(
            key_id="k1",
            nonce_b64="AAAA",
            ciphertext_b64="BBBB",
        ),
        stage_1a_verdict=SecurityVerdict(
            level=SecurityRiskLevel.SAFE,
            stage="1A",
        ),
    )
    assert envelope.schema_version == "2.0.0"
    assert WorkItemEnvelope.model_validate_json(envelope.model_dump_json()) == envelope

    session = ClarificationSession(
        session_id="sess_01",
        participant_ref="a" * 32,
        draft=DraftExtraction(offered_price=Decimal("14000"), unit="quintal"),
        missing_fields=("variety",),
        turn_count=1,
        created_at=now,
        updated_at=now,
        expires_at=now + timedelta(minutes=15),
    )
    assert session.is_expired(now=now + timedelta(minutes=10)) is False
    assert session.is_expired(now=now + timedelta(minutes=15)) is True

    lang_out = LanguageOutput(
        message_id="msg_123",
        text_content="சந்தை விலை தகவல்",
        audio_media_id="meta_media_123",
    )
    assert lang_out.audio_media_id == "meta_media_123"
