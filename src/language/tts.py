"""Pure async in-memory Edge TTS synthesizer (zero Blob storage or SAS URL coupling)."""

from __future__ import annotations

import asyncio
import io
import logging
from typing import Any

logger = logging.getLogger(__name__)

# Edge TTS emits ~48 kbps mono MP3 (~6,000 bytes/sec), not 128 kbps
_EST_BYTES_PER_SECOND = 6000.0
# Edge TTS boundary offset/duration units are 100-nanosecond ticks (10,000,000 ticks = 1 sec)
_TICKS_PER_SECOND = 10_000_000.0


class TTSSynthesisError(Exception):
    """Raised when Edge TTS fails or times out so callers degrade cleanly to TEXT_ONLY."""


class TTSAdapter:
    """Streams Edge TTS MP3 output directly into memory with accurate duration estimation."""

    VOICE_MAP: dict[str, str] = {
        "ta-IN": "ta-IN-ValluvarNeural",
        "ta": "ta-IN-ValluvarNeural",
        "en-IN": "en-IN-PrabhatNeural",
        "en": "en-IN-PrabhatNeural",
    }

    def __init__(
        self,
        *,
        timeout_seconds: float = 8.0,
        enable_tts: bool = True,
    ) -> None:
        self.timeout_seconds = timeout_seconds
        self.enable_tts = enable_tts

    def resolve_voice(self, locale: str) -> str:
        """Select Edge TTS neural voice for a locale tag."""
        return self.VOICE_MAP.get(locale) or self.VOICE_MAP.get(
            locale.split("-", 1)[0].lower(),
            "ta-IN-ValluvarNeural",
        )

    async def _collect_stream(self, communicate: Any) -> tuple[bytes, float]:
        audio_buffer = io.BytesIO()
        max_end_ticks = 0.0

        async for chunk in communicate.stream():
            chunk_type = chunk.get("type")
            if chunk_type == "audio":
                audio_buffer.write(chunk["data"])
            elif chunk_type in {"WordBoundary", "SentenceBoundary"}:
                offset = float(chunk.get("offset", 0.0))
                duration = float(chunk.get("duration", 0.0))
                max_end_ticks = max(max_end_ticks, offset + duration)

        mp3_bytes = audio_buffer.getvalue()
        if max_end_ticks > 0.0:
            duration_sec = round(max_end_ticks / _TICKS_PER_SECOND, 2)
        else:
            duration_sec = round(len(mp3_bytes) / _EST_BYTES_PER_SECOND, 2)
        return mp3_bytes, duration_sec

    async def synthesize_mp3(
        self,
        text: str,
        *,
        locale: str = "ta-IN",
    ) -> tuple[bytes, float]:
        """Synthesize `text` to in-memory MP3 bytes returning `(mp3_bytes, duration_seconds)`."""
        if not self.enable_tts:
            raise TTSSynthesisError("TTS is disabled.")
        if not text or not text.strip():
            raise TTSSynthesisError("Cannot synthesize empty text.")

        voice = self.resolve_voice(locale)
        try:
            import edge_tts

            communicate = edge_tts.Communicate(text=text, voice=voice)
            mp3_bytes, duration_sec = await asyncio.wait_for(
                self._collect_stream(communicate),
                timeout=self.timeout_seconds,
            )
        except TimeoutError as exc:
            logger.warning("TTS synthesis timed out after %.1fs.", self.timeout_seconds)
            raise TTSSynthesisError(f"TTS timed out after {self.timeout_seconds}s") from exc
        except TTSSynthesisError:
            raise
        except Exception as exc:
            logger.warning("TTS synthesis failed (%s).", type(exc).__name__)
            raise TTSSynthesisError(f"TTS failed: {type(exc).__name__}") from exc

        if not mp3_bytes:
            raise TTSSynthesisError("Edge TTS produced zero audio bytes.")

        return mp3_bytes, duration_sec
