"""15-minute multi-turn clarification state machine with ETag optimistic concurrency."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from src.contracts.v1 import (
    ClarificationSession,
    DraftExtraction,
    ExtractionIntent,
    IntelligenceOutput,
    PolicyConfig,
    SecurityRiskLevel,
)
from src.platform.ports import ConcurrencyConflictError, SessionStore

logger = logging.getLogger(__name__)

MAX_ETAG_RETRIES = 3


@dataclass(frozen=True)
class SessionTurnOutcome:
    """Resolved outcome after merging an extraction into any active clarification draft."""

    status: Literal["READY", "NEEDS_CLARIFICATION", "MAX_TURNS_RESET", "IGNORED_MODERATE"]
    draft: DraftExtraction | None = None
    missing_fields: tuple[str, ...] = ()
    session_id: str | None = None
    turn_count: int = 0


def _compute_missing(draft: DraftExtraction) -> tuple[str, ...]:
    missing: list[str] = []
    if not draft.variety:
        missing.append("variety")
    if draft.offered_price is None:
        missing.append("offered_price")
    if not draft.unit:
        missing.append("unit")
    return tuple(missing)


def _extraction_to_draft(
    extraction: IntelligenceOutput,
    default_crop: str,
    default_loc: str,
) -> DraftExtraction:
    return DraftExtraction(
        crop=extraction.crop or default_crop,
        variety=extraction.variety,
        offered_price=extraction.offered_price,
        unit=extraction.unit,
        quantity=extraction.quantity,
        location=extraction.location or default_loc,
    )


def _is_complete_quote(extraction: IntelligenceOutput) -> bool:
    return bool(
        extraction.variety
        and extraction.offered_price is not None
        and extraction.unit
        and "unit" not in extraction.missing_fields
    )


def _merge_drafts(
    existing: DraftExtraction,
    incoming: IntelligenceOutput,
    default_crop: str,
    default_loc: str,
) -> DraftExtraction:
    return DraftExtraction(
        crop=incoming.crop or existing.crop or default_crop,
        variety=incoming.variety or existing.variety,
        offered_price=(
            incoming.offered_price if incoming.offered_price is not None else existing.offered_price
        ),
        unit=incoming.unit if incoming.unit is not None else existing.unit,
        quantity=incoming.quantity if incoming.quantity is not None else existing.quantity,
        location=incoming.location or existing.location or default_loc,
    )


class ClarificationSessionManager:
    """Coordinates 15-minute multi-turn drafts stored in Azure Table Storage."""

    def __init__(
        self,
        session_store: SessionStore,
        policy: PolicyConfig,
        *,
        max_etag_retries: int = MAX_ETAG_RETRIES,
    ) -> None:
        self.session_store = session_store
        self.policy = policy
        self.max_etag_retries = max_etag_retries

    async def resolve_turn(
        self,
        *,
        participant_ref: str,
        extraction: IntelligenceOutput,
        locale_hint: str,
        now: datetime | None = None,
    ) -> SessionTurnOutcome:
        """Advance the multi-turn state machine safely under optimistic concurrency.

        - Never mutates or deletes an active draft for `HIGH_RISK` inputs.
        - On `MODERATE` with no usable trade fields, preserves any existing draft untouched.
        - Complete incoming quotes override stale/open drafts and evaluate immediately.
        """
        current_time = now or datetime.now(UTC)
        ttl = timedelta(minutes=self.policy.session.clarification_ttl_minutes)
        max_turns = self.policy.session.max_turns
        default_crop = self.policy.scope.crop
        default_loc = self.policy.scope.district

        # Security isolation: never corrupt active session on HIGH_RISK
        if extraction.security_classification == SecurityRiskLevel.HIGH_RISK:
            return SessionTurnOutcome(
                status="IGNORED_MODERATE",
                missing_fields=("variety", "offered_price"),
            )

        # Complete new quote overrides any active draft cleanly
        if _is_complete_quote(extraction):
            active, _ = await self.session_store.get_active(participant_ref, now=current_time)
            draft = _extraction_to_draft(extraction, default_crop, default_loc)
            return SessionTurnOutcome(
                status="READY",
                draft=draft,
                missing_fields=(),
                session_id=active.session_id if active is not None else None,
                turn_count=(active.turn_count + 1) if active is not None else 1,
            )

        # Unusable MODERATE / UNSUPPORTED turn with zero extracted fields -> keep existing draft
        has_any_field = bool(
            extraction.variety
            or extraction.offered_price is not None
            or extraction.quantity is not None
        )
        if not has_any_field and (
            extraction.security_classification == SecurityRiskLevel.MODERATE
            or extraction.intent == ExtractionIntent.UNSUPPORTED
        ):
            active, _ = await self.session_store.get_active(participant_ref, now=current_time)
            missing = active.missing_fields if active is not None else ("variety", "offered_price")
            return SessionTurnOutcome(
                status="IGNORED_MODERATE",
                draft=active.draft if active is not None else None,
                missing_fields=missing,
                session_id=active.session_id if active is not None else None,
                turn_count=active.turn_count if active is not None else 0,
            )

        # Partial extraction: load active draft and merge with ETag optimistic retry loop
        last_conflict: ConcurrencyConflictError | None = None
        for attempt in range(1, self.max_etag_retries + 1):
            active, etag = await self.session_store.get_active(participant_ref, now=current_time)

            if active is None:
                draft = _extraction_to_draft(extraction, default_crop, default_loc)
                missing = _compute_missing(draft)
                if not missing:
                    return SessionTurnOutcome(status="READY", draft=draft, turn_count=1)
                session = ClarificationSession(
                    session_id=f"sess_{uuid.uuid4().hex[:12]}",
                    participant_ref=participant_ref,
                    draft=draft,
                    missing_fields=missing,
                    turn_count=1,
                    locale_hint=locale_hint,
                    created_at=current_time,
                    updated_at=current_time,
                    expires_at=current_time + ttl,
                )
                try:
                    await self.session_store.upsert(session, etag=None)
                except ConcurrencyConflictError as exc:
                    last_conflict = exc
                    logger.warning("Session upsert conflict (attempt %d); retrying.", attempt)
                    continue
                return SessionTurnOutcome(
                    status="NEEDS_CLARIFICATION",
                    draft=draft,
                    missing_fields=missing,
                    session_id=session.session_id,
                    turn_count=1,
                )

            merged = _merge_drafts(active.draft, extraction, default_crop, default_loc)
            missing = _compute_missing(merged)
            next_turn = active.turn_count + 1

            if not missing:
                return SessionTurnOutcome(
                    status="READY",
                    draft=merged,
                    missing_fields=(),
                    session_id=active.session_id,
                    turn_count=next_turn,
                )

            if next_turn >= max_turns:
                await self.session_store.delete(participant_ref, session_id=active.session_id)
                return SessionTurnOutcome(
                    status="MAX_TURNS_RESET",
                    draft=None,
                    missing_fields=("variety", "offered_price"),
                    session_id=active.session_id,
                    turn_count=next_turn,
                )

            updated = active.model_copy(
                update={
                    "draft": merged,
                    "missing_fields": missing,
                    "turn_count": next_turn,
                    "updated_at": current_time,
                    "expires_at": current_time + ttl,
                }
            )
            try:
                await self.session_store.upsert(updated, etag=etag)
            except ConcurrencyConflictError as exc:
                last_conflict = exc
                logger.warning("Session ETag conflict (attempt %d); retrying.", attempt)
                continue

            return SessionTurnOutcome(
                status="NEEDS_CLARIFICATION",
                draft=merged,
                missing_fields=missing,
                session_id=updated.session_id,
                turn_count=next_turn,
            )

        if last_conflict is not None:
            raise last_conflict
        raise ConcurrencyConflictError(
            f"Session update failed after {self.max_etag_retries} retries."
        )

    async def clear_session(self, participant_ref: str, session_id: str | None = None) -> None:
        """Delete an active session cleanly after evaluation completes."""
        await self.session_store.delete(participant_ref, session_id=session_id)
