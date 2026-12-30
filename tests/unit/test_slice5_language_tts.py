"""Unit tests chaining real DecisionEngine output into LanguageTemplateEngine & Edge TTS."""

from __future__ import annotations

import asyncio
import datetime
from collections.abc import AsyncIterator
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from src.contracts.v1 import (
    DataFreshnessState,
    DecisionInput,
    FallbackStatus,
    LanguageInput,
    MarketAggregates,
    MarketDataSnapshot,
    MarketObservation,
    Money,
)
from src.decision_engine import DecisionEngine
from src.language import LanguageEngine, LanguageTemplateEngine, TTSAdapter, TTSSynthesisError
from src.policy import load_policy

POLICY_PATH = Path("config/policies/turmeric_erode_v1.yaml")


def _real_decision_bulb_kg() -> Any:
    policy = load_policy(POLICY_PATH)
    engine = DecisionEngine(policy)
    base = datetime.date(2026, 12, 24)
    obs = tuple(
        MarketObservation(
            date=(base - datetime.timedelta(days=i)).isoformat(),
            modal_price=Decimal("14000"),
            market="Salem",
            source="DATA_GOV_IN",
        )
        for i in range(5)
    )
    snap = MarketDataSnapshot(
        snapshot_id="snap_real_01",
        crop="Turmeric",
        variety="Bulb",
        district="Salem",
        observations=obs,
        aggregates=MarketAggregates(
            median=Decimal("14000"),
            mean=Decimal("14000"),
            min=Decimal("13900"),
            max=Decimal("14100"),
            volatility=1.5,
            trend="STABLE",
        ),
        observation_count=5,
        distinct_date_count=5,
        observed_at=base.isoformat(),
        retrieved_at="2026-12-24T00:00:00+00:00",
        freshness_status=DataFreshnessState.FRESH,
        quality_status="APPROVED",
    )
    return policy, engine.evaluate(
        DecisionInput(
            request_id="req_chain_1",
            variety="Bulb",
            district="Salem",
            offered_price=Money(value=Decimal("140"), unit="kg"),
            historical_data=snap,
        )
    )


def test_template_binds_real_decision_evidence_unit_conversion_and_disclosure() -> None:
    policy, decision = _real_decision_bulb_kg()
    templates = LanguageTemplateEngine(policy)

    text_en, disclosure_en, tpl_id = templates.render_decision_response(decision, locale="en-IN")
    assert tpl_id == "tpl_sell_v2"
    assert "Bulb (Kizhangu)" in text_en
    assert "Salem" in text_en
    assert "converted from kg" in text_en
    assert "14,000" in text_en
    assert disclosure_en in text_en

    text_ta, disclosure_ta, _ = templates.render_decision_response(decision, locale="ta-IN")
    assert "கிழங்கு மஞ்சள்" in text_ta
    assert "Salem" in disclosure_ta
    assert disclosure_ta in text_ta

    refusal_ta, _, ref_tpl = templates.render_security_refusal(locale="ta-IN")
    assert ref_tpl == "tpl_security_refusal_v1"
    assert "ஈரோடு மஞ்சள்" in refusal_ta


async def test_tts_boundary_duration_and_timeout_fallback() -> None:
    class _FakeCommunicate:
        def __init__(self, *, text: str, voice: str) -> None:
            _ = (text, voice)

        async def stream(self) -> AsyncIterator[dict[str, Any]]:
            yield {"type": "audio", "data": b"mp3_chunk_1"}
            yield {"type": "SentenceBoundary", "offset": 5_000_000, "duration": 35_000_000}
            yield {"type": "audio", "data": b"mp3_chunk_2"}

    tts = TTSAdapter(timeout_seconds=2.0, enable_tts=True)
    with patch("edge_tts.Communicate", _FakeCommunicate):
        audio, duration = await tts.synthesize_mp3("சோதனை", locale="ta-IN")
    assert audio == b"mp3_chunk_1mp3_chunk_2"
    assert duration == 4.0  # (5M + 35M) / 10M ticks

    class _SlowCommunicate:
        def __init__(self, *, text: str, voice: str) -> None:
            _ = (text, voice)

        async def stream(self) -> AsyncIterator[dict[str, Any]]:
            await asyncio.sleep(5.0)
            yield {"type": "audio", "data": b"late"}

    slow_tts = TTSAdapter(timeout_seconds=0.05, enable_tts=True)
    with patch("edge_tts.Communicate", _SlowCommunicate), pytest.raises(TTSSynthesisError):
        await slow_tts.synthesize_mp3("தாமதம்", locale="ta-IN")


async def test_language_engine_preserves_clarification_tts_fallback() -> None:
    policy, decision = _real_decision_bulb_kg()
    disabled_tts = TTSAdapter(enable_tts=False)
    engine = LanguageEngine(policy, tts_adapter=disabled_tts)

    clarify = await engine.render_clarification(
        ["variety"],
        LanguageInput(message_id="m1", kind="voice", locale_hint="ta-IN"),
    )
    assert clarify.audio_bytes is None
    assert clarify.output.fallback_status == FallbackStatus.TEXT_ONLY

    refusal = await engine.render_security_refusal(
        LanguageInput(message_id="m2", kind="voice", locale_hint="ta-IN")
    )
    assert refusal.audio_bytes is None
    assert refusal.output.fallback_status == FallbackStatus.SECURITY_REFUSAL

    dec = await engine.render_decision(
        decision,
        LanguageInput(message_id="m3", kind="text", locale_hint="en-IN"),
    )
    assert dec.audio_bytes is None
    assert dec.output.fallback_status == FallbackStatus.NONE
    assert dec.output.source_disclosure is not None
    assert dec.output.source_disclosure in dec.output.text_content
