"""Unit tests for the pure PolicyConfig-injected DecisionEngine."""

from __future__ import annotations

import datetime
from decimal import Decimal
from pathlib import Path

import pytest

from src.contracts.v1 import (
    ActionType,
    DataFreshnessState,
    DecisionInput,
    MarketAggregates,
    MarketDataSnapshot,
    MarketObservation,
    Money,
    ReasonCode,
)
from src.decision_engine import DecisionEngine
from src.policy import load_policy

POLICY_PATH = Path("config/policies/turmeric_erode_v1.yaml")


def _make_snapshot(
    *,
    median: Decimal = Decimal("14000"),
    volatility: float = 2.0,
    distinct_dates: int = 7,
    freshness: DataFreshnessState = DataFreshnessState.FRESH,
    crop: str = "Turmeric",
    variety: str = "Finger",
    district: str = "Erode",
) -> MarketDataSnapshot:
    base = datetime.date(2026, 12, 24)
    obs = tuple(
        MarketObservation(
            date=(base - datetime.timedelta(days=i)).isoformat(),
            modal_price=median,
            market=district,
            source="DATA_GOV_IN",
        )
        for i in range(distinct_dates)
    )
    return MarketDataSnapshot(
        snapshot_id="snap_test_01",
        crop=crop,
        variety=variety,
        district=district,
        observations=obs,
        aggregates=MarketAggregates(
            median=median,
            mean=median,
            min=median - Decimal("200"),
            max=median + Decimal("200"),
            volatility=volatility,
            trend="STABLE",
        ),
        observation_count=len(obs),
        distinct_date_count=distinct_dates,
        observed_at=base.isoformat(),
        retrieved_at="2026-12-24T00:00:00+00:00",
        freshness_status=freshness,
        quality_status="APPROVED",
    )


def test_decision_engine_default_policy_boundaries_and_hold_reason_code() -> None:
    policy = load_policy(POLICY_PATH)
    engine = DecisionEngine(policy)
    snap = _make_snapshot(median=Decimal("10000"))

    sell = engine.evaluate(
        DecisionInput(
            request_id="r1",
            variety="Finger",
            offered_price=Money(value=Decimal("9000")),
            historical_data=snap,
        )
    )
    assert sell.action == ActionType.SELL
    assert sell.offer_ratio == Decimal("0.9000")
    assert ReasonCode.OFFER_AT_OR_ABOVE_REFERENCE in sell.explanation.reason_codes

    negotiate = engine.evaluate(
        DecisionInput(
            request_id="r2",
            variety="Finger",
            offered_price=Money(value=Decimal("8000")),
            historical_data=snap,
        )
    )
    assert negotiate.action == ActionType.NEGOTIATE
    assert ReasonCode.OFFER_BELOW_REFERENCE in negotiate.explanation.reason_codes

    hold = engine.evaluate(
        DecisionInput(
            request_id="r3",
            variety="Finger",
            offered_price=Money(value=Decimal("7990")),
            historical_data=snap,
        )
    )
    assert hold.action == ActionType.HOLD
    assert ReasonCode.OFFER_MATERIALLY_LOW in hold.explanation.reason_codes


def test_ocp_changing_policy_thresholds_flips_action_without_code_edit() -> None:
    base_policy = load_policy(POLICY_PATH)
    snap = _make_snapshot(median=Decimal("10000"))
    inp = DecisionInput(
        request_id="ocp_1",
        variety="Finger",
        offered_price=Money(value=Decimal("8500")),  # 0.85 ratio
        historical_data=snap,
    )

    # Default policy (0.80 / 0.90): 0.85 -> NEGOTIATE
    assert DecisionEngine(base_policy).evaluate(inp).action == ActionType.NEGOTIATE

    # Relaxed policy (0.70 / 0.78): 0.85 -> SELL
    relaxed = base_policy.model_copy(
        update={
            "thresholds": base_policy.thresholds.model_copy(
                update={"sell_ratio": Decimal("0.78"), "negotiate_ratio": Decimal("0.70")}
            )
        }
    )
    assert DecisionEngine(relaxed).evaluate(inp).action == ActionType.SELL

    # Strict policy (0.88 / 0.95): 0.85 -> HOLD
    strict = base_policy.model_copy(
        update={
            "thresholds": base_policy.thresholds.model_copy(
                update={"sell_ratio": Decimal("0.95"), "negotiate_ratio": Decimal("0.88")}
            )
        }
    )
    strict_out = DecisionEngine(strict).evaluate(inp)
    assert strict_out.action == ActionType.HOLD
    assert ReasonCode.OFFER_MATERIALLY_LOW in strict_out.explanation.reason_codes


@pytest.mark.parametrize(
    ("amount", "unit"),
    [
        (Decimal("140"), "kg"),
        (Decimal("9100"), "bag"),
        (Decimal("140000"), "tonne"),
    ],
)
def test_decision_engine_converts_units_to_canonical_quintal(
    amount: Decimal,
    unit: str,
) -> None:
    engine = DecisionEngine(load_policy(POLICY_PATH))
    snap = _make_snapshot(median=Decimal("14000"), variety="Bulb", district="Salem")
    out = engine.evaluate(
        DecisionInput(
            request_id="u1",
            variety="Bulb",
            district="Salem",
            offered_price=Money(value=amount, unit=unit),
            historical_data=snap,
        )
    )
    assert out.action == ActionType.SELL
    assert out.offer.unit == "quintal"
    assert out.offer.value == Decimal("14000.00")
    assert out.offer_ratio == Decimal("1.0000")
    assert ReasonCode.UNIT_CONVERTED in out.explanation.reason_codes
    assert out.explanation.facts["unit_converted_from"] == unit
    assert out.explanation.facts["crop"] == "Turmeric"
    assert out.explanation.facts["variety"] == "Bulb"
    assert out.explanation.facts["district"] == "Salem"
    assert out.evidence.variety == "Bulb"
    assert out.evidence.district == "Salem"


def test_decision_engine_evidence_gate_wait_and_confidence_caps() -> None:
    engine = DecisionEngine(load_policy(POLICY_PATH))

    mismatch = engine.evaluate(
        DecisionInput(
            request_id="g1",
            variety="Bulb",
            offered_price=Money(value=Decimal("14000")),
            historical_data=_make_snapshot(variety="Finger"),
        )
    )
    assert mismatch.action == ActionType.WAIT
    assert mismatch.confidence.value == 0.0
    assert ReasonCode.VARIETY_MISMATCH_RISK in mismatch.explanation.reason_codes

    low_conf = engine.evaluate(
        DecisionInput(
            request_id="g2",
            variety="Finger",
            offered_price=Money(value=Decimal("14000")),
            historical_data=_make_snapshot(),
            extraction_confidence=0.45,
        )
    )
    assert low_conf.action == ActionType.WAIT
    assert ReasonCode.EXTRACTION_UNCERTAIN in low_conf.explanation.reason_codes

    severe_vol = engine.evaluate(
        DecisionInput(
            request_id="g3",
            variety="Finger",
            offered_price=Money(value=Decimal("14000")),
            historical_data=_make_snapshot(volatility=18.0),
        )
    )
    assert severe_vol.action == ActionType.WAIT
    assert ReasonCode.HIGH_VOLATILITY in severe_vol.explanation.reason_codes

    stale = engine.evaluate(
        DecisionInput(
            request_id="g4",
            variety="Finger",
            offered_price=Money(value=Decimal("14000")),
            historical_data=_make_snapshot(freshness=DataFreshnessState.STALE),
        )
    )
    assert stale.action == ActionType.SELL
    assert stale.confidence.value <= 65.0
    assert "STALE_DATA_CAP_65" in stale.confidence.caps_applied
