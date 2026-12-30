"""Unit tests for 15-minute multi-turn ClarificationSessionManager (Scenarios A-F + ETag 412)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from src.contracts.v1 import (
    ClarificationSession,
    ExtractionIntent,
    IntelligenceOutput,
    SecurityRiskLevel,
)
from src.platform.memory_storage import InMemorySessionStore
from src.platform.ports import ConcurrencyConflictError
from src.policy import load_policy
from src.worker import ClarificationSessionManager

POLICY_PATH = Path("config/policies/turmeric_erode_v1.yaml")


def _ext(
    *,
    variety: str | None = None,
    price: str | None = None,
    unit: str | None = "quintal",
    intent: ExtractionIntent = ExtractionIntent.CLARIFICATION_NEEDED,
    security: SecurityRiskLevel = SecurityRiskLevel.SAFE,
) -> IntelligenceOutput:
    return IntelligenceOutput(
        crop="Turmeric",
        variety=variety,
        offered_price=Decimal(price) if price is not None else None,
        unit=unit,
        confidence=0.9,
        intent=intent,
        security_classification=security,
    )


async def test_scenario_a_tamil_merge_and_clear() -> None:
    policy = load_policy(POLICY_PATH)
    store = InMemorySessionStore()
    mgr = ClarificationSessionManager(store, policy)
    ref = "aa" + "1" * 30
    t0 = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)

    # Turn 1: price only -> NEEDS_CLARIFICATION
    r1 = await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(price="14000"),
        locale_hint="ta-IN",
        now=t0,
    )
    assert r1.status == "NEEDS_CLARIFICATION"
    assert r1.missing_fields == ("variety",)
    assert r1.session_id is not None

    # Turn 2: variety only (2 min later) -> READY with merged draft
    r2 = await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(variety="Finger"),
        locale_hint="ta-IN",
        now=t0 + timedelta(minutes=2),
    )
    assert r2.status == "READY"
    assert r2.draft is not None
    assert r2.draft.variety == "Finger"
    assert r2.draft.offered_price == Decimal("14000")
    assert r2.session_id == r1.session_id

    await mgr.clear_session(ref, session_id=r2.session_id)
    active, _ = await store.get_active(ref, now=t0 + timedelta(minutes=3))
    assert active is None


async def test_scenario_b_ttl_expiry_resets_draft() -> None:
    policy = load_policy(POLICY_PATH)
    store = InMemorySessionStore()
    mgr = ClarificationSessionManager(store, policy)
    ref = "bb" + "2" * 30
    t0 = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)

    await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(price="14000"),
        locale_hint="ta-IN",
        now=t0,
    )

    # 18 minutes later (> 15 min TTL) -> old price discarded; asks for price
    r2 = await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(variety="Finger"),
        locale_hint="ta-IN",
        now=t0 + timedelta(minutes=18),
    )
    assert r2.status == "NEEDS_CLARIFICATION"
    assert r2.missing_fields == ("offered_price",)
    assert r2.turn_count == 1


async def test_scenario_c_new_complete_quote_overrides_open_draft() -> None:
    policy = load_policy(POLICY_PATH)
    store = InMemorySessionStore()
    mgr = ClarificationSessionManager(store, policy)
    ref = "cc" + "3" * 30
    t0 = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)

    await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(price="14000"),
        locale_hint="ta-IN",
        now=t0,
    )

    r2 = await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(
            variety="Bulb",
            price="12500",
            intent=ExtractionIntent.PRICE_EVALUATION,
        ),
        locale_hint="ta-IN",
        now=t0 + timedelta(minutes=1),
    )
    assert r2.status == "READY"
    assert r2.draft is not None
    assert r2.draft.variety == "Bulb"
    assert r2.draft.offered_price == Decimal("12500")


async def test_scenario_d_e_audio_text_merge_and_security_interrupt_preserves_draft() -> None:
    policy = load_policy(POLICY_PATH)
    store = InMemorySessionStore()
    mgr = ClarificationSessionManager(store, policy)
    ref = "dd" + "4" * 30
    t0 = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)

    # Turn 1 (audio): variety only
    t1 = await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(variety="Bulb"),
        locale_hint="ta-IN",
        now=t0,
    )
    assert t1.status == "NEEDS_CLARIFICATION"

    # Security interrupt (HIGH_RISK) MUST NOT modify or delete draft
    sec = await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(security=SecurityRiskLevel.HIGH_RISK, intent=ExtractionIntent.UNSUPPORTED),
        locale_hint="ta-IN",
        now=t0 + timedelta(minutes=1),
    )
    assert sec.status == "IGNORED_MODERATE"
    still_there, _ = await store.get_active(ref, now=t0 + timedelta(minutes=2))
    assert still_there is not None and still_there.draft.variety == "Bulb"

    # Turn 2 (text): price completes the preserved draft!
    t2 = await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(price="13200"),
        locale_hint="ta-IN",
        now=t0 + timedelta(minutes=3),
    )
    assert t2.status == "READY"
    assert t2.draft is not None
    assert t2.draft.variety == "Bulb"
    assert t2.draft.offered_price == Decimal("13200")


async def test_scenario_f_max_turns_reset_and_etag_conflict_retry() -> None:
    policy = load_policy(POLICY_PATH)
    store = InMemorySessionStore()
    mgr = ClarificationSessionManager(store, policy)
    ref = "ee" + "5" * 30
    t0 = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)

    await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(price="14000"),
        locale_hint="ta-IN",
        now=t0,
    )
    # Turn 2 still missing variety
    r2 = await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(price="14100"),
        locale_hint="ta-IN",
        now=t0 + timedelta(minutes=1),
    )
    assert r2.status == "NEEDS_CLARIFICATION" and r2.turn_count == 2

    # Turn 3 hits max_turns (3) -> resets and deletes session
    r3 = await mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(price="14200"),
        locale_hint="ta-IN",
        now=t0 + timedelta(minutes=2),
    )
    assert r3.status == "MAX_TURNS_RESET"
    gone, _ = await store.get_active(ref, now=t0 + timedelta(minutes=3))
    assert gone is None

    # ETag 412 retry succeeds on second attempt
    class _FlakyOnceStore(InMemorySessionStore):
        def __init__(self) -> None:
            super().__init__()
            self.failed_once = False

        async def upsert(
            self,
            session: ClarificationSession,
            *,
            etag: str | None = None,
        ) -> str:
            if etag is not None and not self.failed_once:
                self.failed_once = True
                raise ConcurrencyConflictError("Simulated HTTP 412")
            return await super().upsert(session, etag=etag)

    flaky = _FlakyOnceStore()
    flaky_mgr = ClarificationSessionManager(flaky, policy)
    await flaky_mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(price="14000"),
        locale_hint="ta-IN",
        now=t0,
    )
    retried = await flaky_mgr.resolve_turn(
        participant_ref=ref,
        extraction=_ext(price="14100"),
        locale_hint="ta-IN",
        now=t0 + timedelta(minutes=1),
    )
    assert retried.status == "NEEDS_CLARIFICATION"
    assert flaky.failed_once is True
