"""Full async 7-stage WorkerPipeline orchestrated purely via narrow Protocols."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from src.contracts.v1 import (
    DecisionInput,
    IntelligenceInput,
    LanguageInput,
    Money,
    PolicyConfig,
    ProcessingStatus,
    Quantity,
    SecurityRiskLevel,
    WorkItemEnvelope,
)
from src.data.reader import MarketSnapshotReader
from src.decision_engine import DecisionEngine
from src.language import LanguageEngine, RenderedResponse
from src.platform.ports import (
    DedupStore,
    ExtractionProvider,
    MediaChannel,
    ObjectStore,
    TargetCipher,
)
from src.platform.security import build_target_aad
from src.platform.telemetry import TelemetryManager
from src.settings import AppSettings
from src.worker.session_manager import ClarificationSessionManager

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class PipelineResult:
    """Typed execution summary emitted by `WorkerPipeline.process_envelope()`."""

    status: str
    message_id: str
    action: str | None = None
    outbound_text_id: str | None = None
    outbound_audio_id: str | None = None


class WorkerPipeline:
    """Async 7-stage message pipeline with zero cleartext PII persistence or logging."""

    def __init__(
        self,
        *,
        settings: AppSettings,
        policy: PolicyConfig,
        object_store: ObjectStore,
        dedup_store: DedupStore,
        session_manager: ClarificationSessionManager,
        snapshot_reader: MarketSnapshotReader,
        decision_engine: DecisionEngine,
        extraction_provider: ExtractionProvider,
        language_engine: LanguageEngine,
        media_channel: MediaChannel,
        target_cipher: TargetCipher,
    ) -> None:
        self.settings = settings
        self.policy = policy
        self.object_store = object_store
        self.dedup_store = dedup_store
        self.session_manager = session_manager
        self.snapshot_reader = snapshot_reader
        self.decision_engine = decision_engine
        self.extraction_provider = extraction_provider
        self.language_engine = language_engine
        self.media_channel = media_channel
        self.target_cipher = target_cipher

    async def _send_rendered(
        self,
        envelope: WorkItemEnvelope,
        rendered: RenderedResponse,
    ) -> tuple[str | None, str | None]:
        """Decrypt delivery target in memory ONLY at send time, then transmit."""
        aad = build_target_aad(
            envelope.message_id,
            envelope.participant_ref,
            envelope.conversation_ref,
        )
        target = self.target_cipher.decrypt(envelope.encrypted_target, aad=aad)

        text_id = await self.media_channel.send_text(
            target,
            rendered.output.text_content,
            inbound_timestamp=envelope.received_at,
        )

        audio_id: str | None = None
        if rendered.audio_bytes is not None:
            try:
                uploaded_id = await self.media_channel.upload_media(
                    rendered.audio_bytes,
                    mime_type=rendered.output.media_content_type or "audio/mpeg",
                    filename=f"{envelope.message_id}.mp3",
                )
                audio_id = await self.media_channel.send_audio(target, uploaded_id)
            except Exception as exc:
                logger.warning(
                    "Outbound voice delivery failed (%s); degraded cleanly to text-only.",
                    type(exc).__name__,
                )
        return text_id, audio_id

    async def _safe_mark_status(
        self,
        envelope: WorkItemEnvelope,
        status: ProcessingStatus,
    ) -> None:
        await self.dedup_store.mark_status(
            envelope.provider,
            envelope.provider_message_id,
            status,
        )

    async def process_envelope(self, envelope: WorkItemEnvelope) -> PipelineResult:
        """Execute Stages 0-7 for a dequeued `WorkItemEnvelope`."""
        token = TelemetryManager.set_trace_context(
            correlation_id=envelope.correlation_id,
            message_id=envelope.message_id,
            provider_message_id=envelope.provider_message_id,
            participant_ref=envelope.participant_ref,
        )
        try:
            locale = envelope.locale_hint or self.policy.default_locale
            is_voice = envelope.input.kind == "audio"
            lang_input = LanguageInput(
                message_id=envelope.message_id,
                channel=envelope.channel,
                kind="voice" if is_voice else "text",
                locale_hint=locale,
            )

            # Stage 0: Stage 1A HIGH_RISK short-circuit (0 LLM calls, session untouched)
            if envelope.stage_1a_verdict.level == SecurityRiskLevel.HIGH_RISK:
                logger.warning(
                    "Stage 1A HIGH_RISK short-circuit (reasons=%s).",
                    ",".join(envelope.stage_1a_verdict.reason_codes),
                )
                refusal = await self.language_engine.render_security_refusal(lang_input)
                text_id, _ = await self._send_rendered(envelope, refusal)
                await self._safe_mark_status(envelope, ProcessingStatus.REFUSED_SECURITY)
                return PipelineResult(
                    status="REFUSED_SECURITY_1A",
                    message_id=envelope.message_id,
                    outbound_text_id=text_id,
                )

            # Stage 1: Inbound audio download (real 2-step Meta Media API)
            intel_input = IntelligenceInput(
                message_id=envelope.message_id,
                kind=envelope.input.kind,
                text=envelope.stage_1a_verdict.sanitized_text or envelope.input.text,
                media_id=envelope.input.media_id,
                media_ref=envelope.input.media_ref,
                media_content_type=envelope.input.media_content_type,
                locale_hint=locale,
                correlation_id=envelope.correlation_id,
            )

            # Stage 2: Single-call Stage 1B Extraction + Safety Classification
            if is_voice:
                if not envelope.input.media_id:
                    clarify = await self.language_engine.render_clarification(
                        ("variety", "offered_price"), lang_input
                    )
                    text_id, audio_id = await self._send_rendered(envelope, clarify)
                    await self._safe_mark_status(
                        envelope, ProcessingStatus.WAITING_FOR_CLARIFICATION
                    )
                    return PipelineResult(
                        status="CLARIFICATION_NEEDED",
                        message_id=envelope.message_id,
                        outbound_text_id=text_id,
                        outbound_audio_id=audio_id,
                    )
                audio_bytes, mime_type = await self.media_channel.fetch_media(
                    envelope.input.media_id,
                    expected_mime=envelope.input.media_content_type,
                )
                extraction = await self.extraction_provider.extract_from_audio(
                    intel_input,
                    audio_bytes=audio_bytes,
                    mime_type=mime_type,
                )
            else:
                sanitized = envelope.stage_1a_verdict.sanitized_text or envelope.input.text or ""
                extraction = await self.extraction_provider.extract_from_text(
                    intel_input,
                    sanitized_text=sanitized,
                )

            if extraction.security_classification == SecurityRiskLevel.HIGH_RISK:
                logger.warning(
                    "Stage 1B HIGH_RISK short-circuit (reason=%s).",
                    extraction.security_reason or "UNSPECIFIED",
                )
                refusal = await self.language_engine.render_security_refusal(lang_input)
                text_id, _ = await self._send_rendered(envelope, refusal)
                await self._safe_mark_status(envelope, ProcessingStatus.REFUSED_SECURITY)
                return PipelineResult(
                    status="REFUSED_SECURITY_1B",
                    message_id=envelope.message_id,
                    outbound_text_id=text_id,
                )

            # Stage 3: 15-Minute Multi-Turn Clarification State Machine
            turn = await self.session_manager.resolve_turn(
                participant_ref=envelope.participant_ref,
                extraction=extraction,
                locale_hint=locale,
            )
            if turn.status != "READY" or turn.draft is None:
                clarify = await self.language_engine.render_clarification(
                    turn.missing_fields, lang_input
                )
                text_id, audio_id = await self._send_rendered(envelope, clarify)
                await self._safe_mark_status(envelope, ProcessingStatus.WAITING_FOR_CLARIFICATION)
                return PipelineResult(
                    status=turn.status,
                    message_id=envelope.message_id,
                    outbound_text_id=text_id,
                    outbound_audio_id=audio_id,
                )

            draft = turn.draft
            if draft.variety is None or draft.offered_price is None:
                clarify = await self.language_engine.render_clarification(
                    ("variety", "offered_price"), lang_input
                )
                text_id, audio_id = await self._send_rendered(envelope, clarify)
                await self._safe_mark_status(envelope, ProcessingStatus.WAITING_FOR_CLARIFICATION)
                return PipelineResult(
                    status="NEEDS_CLARIFICATION",
                    message_id=envelope.message_id,
                    outbound_text_id=text_id,
                    outbound_audio_id=audio_id,
                )
            crop = draft.crop or self.policy.scope.crop
            district = draft.location or self.policy.scope.district
            unit = draft.unit or self.policy.units.canonical_unit

            # Stage 4: Bounded LRU+TTL Market Snapshot Lookup
            snapshot = await self.snapshot_reader.get_latest_snapshot(
                commodity=crop,
                variety=draft.variety,
                district=district,
            )

            # Stage 5: Pure Policy-Injected Decision Engine
            quantity = (
                Quantity(value=draft.quantity, unit=unit) if draft.quantity is not None else None
            )
            decision_input = DecisionInput(
                request_id=envelope.message_id,
                crop=crop,
                variety=draft.variety,
                district=district,
                offered_price=Money(value=draft.offered_price, unit=unit),
                quantity=quantity,
                historical_data=snapshot,
                extraction_confidence=extraction.confidence,
                policy_version=self.policy.policy_version,
            )
            decision = self.decision_engine.evaluate(decision_input)

            # Stage 6: Evidence-Bound Templates + In-Memory Edge TTS
            rendered = await self.language_engine.render_decision(decision, lang_input)

            # Stage 7: Just-in-Time Decrypt & Outbound Meta Media Send
            text_id, audio_id = await self._send_rendered(envelope, rendered)
            if turn.session_id is not None:
                await self.session_manager.clear_session(
                    envelope.participant_ref,
                    session_id=turn.session_id,
                )
            await self._safe_mark_status(envelope, ProcessingStatus.DELIVERED)

            return PipelineResult(
                status="SUCCESS",
                message_id=envelope.message_id,
                action=decision.action.value,
                outbound_text_id=text_id,
                outbound_audio_id=audio_id,
            )
        finally:
            TelemetryManager.reset_trace_context(token)

    async def handle_queue_item(self, envelope: WorkItemEnvelope) -> dict[str, Any]:
        """Convenience dict serializer for diagnostics/tests."""
        res = await self.process_envelope(envelope)
        return {
            "status": res.status,
            "message_id": res.message_id,
            "action": res.action,
            "outbound_text_id": res.outbound_text_id,
            "outbound_audio_id": res.outbound_audio_id,
        }
