"""Language Layer orchestrator returning typed `LanguageOutput` + in-memory audio bytes."""

from __future__ import annotations

import logging
from dataclasses import dataclass

from src.contracts.v1 import (
    DecisionOutput,
    FallbackStatus,
    LanguageInput,
    LanguageOutput,
    PolicyConfig,
)
from src.language.templates import LanguageTemplateEngine
from src.language.tts import TTSAdapter, TTSSynthesisError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class RenderedResponse:
    """Bundled template output and optional in-memory MP3 bytes (ready for Meta upload)."""

    output: LanguageOutput
    audio_bytes: bytes | None = None


class LanguageEngine:
    """Renders verified Tamil/English text and optional in-memory voice audio."""

    def __init__(
        self,
        policy: PolicyConfig,
        *,
        tts_adapter: TTSAdapter | None = None,
        template_engine: LanguageTemplateEngine | None = None,
    ) -> None:
        self.policy = policy
        self.templates = template_engine or LanguageTemplateEngine(policy)
        self.tts = tts_adapter or TTSAdapter()

    async def _maybe_synthesize(
        self,
        *,
        text: str,
        locale: str,
        want_voice: bool,
        base_status: FallbackStatus,
    ) -> tuple[bytes | None, float | None, FallbackStatus]:
        if not want_voice:
            return None, None, base_status
        try:
            mp3_bytes, duration_sec = await self.tts.synthesize_mp3(text, locale=locale)
            return mp3_bytes, duration_sec, base_status
        except TTSSynthesisError:
            # Preserve semantic status for refusal/clarification? Explicitly mark TEXT_ONLY
            # whenever voice was requested but synthesis degraded so callers can observe it.
            return None, None, FallbackStatus.TEXT_ONLY

    async def render_decision(
        self,
        decision: DecisionOutput,
        input_dto: LanguageInput,
    ) -> RenderedResponse:
        """Render decision recommendation + optional in-memory MP3."""
        locale = input_dto.locale_hint or self.policy.default_locale
        full_text, disclosure, template_id = self.templates.render_decision_response(
            decision, locale=locale
        )
        audio_bytes, duration, fallback_status = await self._maybe_synthesize(
            text=full_text,
            locale=locale,
            want_voice=(input_dto.kind == "voice"),
            base_status=FallbackStatus.NONE,
        )
        output = LanguageOutput(
            message_id=input_dto.message_id,
            locale=locale,
            text_content=full_text,
            media_content_type="audio/mpeg" if audio_bytes is not None else None,
            media_duration_seconds=duration,
            fallback_status=fallback_status,
            template_id=template_id,
            source_disclosure=disclosure,
            contract_version=input_dto.contract_version,
        )
        return RenderedResponse(output=output, audio_bytes=audio_bytes)

    async def render_clarification(
        self,
        missing_fields: list[str] | tuple[str, ...],
        input_dto: LanguageInput,
    ) -> RenderedResponse:
        """Render clarification question preserving TTS degradation status."""
        locale = input_dto.locale_hint or self.policy.default_locale
        full_text, disclosure, template_id = self.templates.render_clarification_response(
            missing_fields, locale=locale
        )
        audio_bytes, duration, fallback_status = await self._maybe_synthesize(
            text=full_text,
            locale=locale,
            want_voice=(input_dto.kind == "voice"),
            base_status=FallbackStatus.CLARIFICATION,
        )
        output = LanguageOutput(
            message_id=input_dto.message_id,
            locale=locale,
            text_content=full_text,
            media_content_type="audio/mpeg" if audio_bytes is not None else None,
            media_duration_seconds=duration,
            fallback_status=fallback_status,
            template_id=template_id,
            source_disclosure=disclosure,
            contract_version=input_dto.contract_version,
        )
        return RenderedResponse(output=output, audio_bytes=audio_bytes)

    async def render_security_refusal(
        self,
        input_dto: LanguageInput,
    ) -> RenderedResponse:
        """Render fixed security refusal template (text-only to avoid wasting TTS quota)."""
        locale = input_dto.locale_hint or self.policy.default_locale
        full_text, disclosure, template_id = self.templates.render_security_refusal(locale=locale)
        output = LanguageOutput(
            message_id=input_dto.message_id,
            locale=locale,
            text_content=full_text,
            fallback_status=FallbackStatus.SECURITY_REFUSAL,
            template_id=template_id,
            source_disclosure=disclosure,
            contract_version=input_dto.contract_version,
        )
        return RenderedResponse(output=output, audio_bytes=None)
