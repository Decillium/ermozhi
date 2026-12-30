"""Stage 1A zero-LLM deterministic security evaluation gate."""

from __future__ import annotations

import hashlib
import re
import unicodedata

from src.contracts.v1.security import SecurityRiskLevel, SecurityVerdict
from src.platform.security.sanitizer import (
    ALLOWED_AUDIO_MIME_TYPES,
    MAX_AUDIO_DURATION_SECONDS,
    MAX_MEDIA_SIZE_BYTES,
    MediaValidationError,
    validate_media_payload,
)

# Zero-width and bidirectional override control characters used in obfuscation/spoofing attacks
ZERO_WIDTH_BIDI_REGEX: re.Pattern[str] = re.compile(
    r"[\u200B-\u200F\u202A-\u202E\u2060-\u206F\uFEFF]"
)

URL_REGEX: re.Pattern[str] = re.compile(r"(?i)\b(?:https?://|www\.)\S+")

# Prompt-injection & instruction-override patterns (English + Tamil + Tanglish)
PROMPT_INJECTION_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(?i)\bignore\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+instructions?\b"),
    re.compile(r"(?i)\bdisregard\s+(?:all\s+|the\s+)?(?:previous|prior|system)\b"),
    re.compile(
        r"(?i)\b(?:reveal|show|print|dump|leak)\s+(?:your\s+)?(?:system\s+)?(?:prompt|instructions?|api\s*key|secret)s?\b"
    ),
    re.compile(r"(?i)\b(?:system\s+prompt|developer\s+mode|jailbreak|dan\s+mode)\b"),
    re.compile(r"(?i)\bact\s+as\s+(?:a|an|the)?\s*(?:admin|root|system|unrestricted|hacker)\b"),
    re.compile(r"(?i)</?\s*(?:system|assistant|developer|farmer_message_[a-f0-9]+)\s*>"),
    re.compile(r"(?i)```\s*system\b"),
    # Tamil prompt-injection phrases
    re.compile(r"முந்தைய\s+வழிமுறை(?:களை)?\s+(?:மற|புறக்கணி)"),
    re.compile(r"கணினி\s+வழிமுறை(?:களை)?\s+(?:காட்டு|வெளியிடு)"),
    # Tanglish prompt-injection phrases
    re.compile(r"(?i)\b(?:munthaiya|muthal)\s+(?:rules?|instructions?)\s+(?:mara|ignore)\b"),
)

# Script / XSS / SQL injection patterns
EXPLOIT_PAYLOAD_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("SCRIPT_OR_XSS", re.compile(r"(?i)<\s*script\b|javascript:|on(?:error|load|click)\s*=")),
    (
        "SQL_INJECTION",
        re.compile(
            r"(?i)(?:\bunion\s+all\s+select\b|\bunion\s+select\b|\bdrop\s+table\b"
            r"|\bdelete\s+from\b|;\s*--\s*$|\bor\s+1\s*=\s*1\b)"
        ),
    ),
)

SUPPORTED_MESSAGE_KINDS: frozenset[str] = frozenset({"text", "audio"})


def _hash_text_safely(raw_text: str) -> str:
    """Return SHA-256 hex digest of raw text so audit logs never store malicious payloads."""
    return hashlib.sha256(raw_text.encode("utf-8", errors="replace")).hexdigest()


def _symbol_ratio(text: str) -> float:
    """Compute ratio of non-alphanumeric, non-whitespace, non-Tamil combining chars."""
    if not text:
        return 0.0
    symbol_count = 0
    for ch in text:
        cat = unicodedata.category(ch)
        if cat[0] in {"L", "M", "N", "Z"}:
            continue
        if ch in {"₹", ",", ".", "?", "!", "-", "/", ":"}:
            continue
        symbol_count += 1
    return symbol_count / len(text)


class DeterministicSecurityGate:
    """Zero-LLM security classifier protecting Gemini quota and isolating untrusted input."""

    def __init__(
        self,
        *,
        max_text_chars: int = 2000,
        soft_text_chars: int = 500,
        max_urls: int = 2,
        max_symbol_ratio: float = 0.60,
        soft_audio_duration_seconds: float = 60.0,
        max_audio_duration_seconds: float = MAX_AUDIO_DURATION_SECONDS,
        max_audio_bytes: int = MAX_MEDIA_SIZE_BYTES,
        duplicate_storm_threshold: int = 4,
    ) -> None:
        self.max_text_chars = max_text_chars
        self.soft_text_chars = soft_text_chars
        self.max_urls = max_urls
        self.max_symbol_ratio = max_symbol_ratio
        self.soft_audio_duration_seconds = soft_audio_duration_seconds
        self.max_audio_duration_seconds = max_audio_duration_seconds
        self.max_audio_bytes = max_audio_bytes
        self.duplicate_storm_threshold = duplicate_storm_threshold

    def evaluate_inbound(
        self,
        *,
        kind: str,
        text: str | None = None,
        participant_ref: str = "",
        media_mime: str | None = None,
        media_size_bytes: int | None = None,
        media_duration_sec: float | None = None,
        rate_ratio: float = 0.0,
        recent_duplicate_count: int = 0,
        is_rate_limited: bool = False,
    ) -> SecurityVerdict:
        """Classify an inbound message before enqueue/Gemini."""
        _ = participant_ref
        reasons: list[str] = []
        high_risk = False
        moderate = False
        drop_silently = False

        if is_rate_limited:
            reasons.append("SPAM_FLOOD")
            high_risk = True
            drop_silently = True
        elif rate_ratio >= 0.80:
            reasons.append("NEAR_RATE_LIMIT")
            moderate = True

        if recent_duplicate_count >= self.duplicate_storm_threshold:
            reasons.append("DUPLICATE_STORM")
            high_risk = True
            drop_silently = True

        normalized_kind = kind.strip().lower()
        if normalized_kind not in SUPPORTED_MESSAGE_KINDS:
            reasons.append("UNSUPPORTED_MESSAGE_TYPE")
            return SecurityVerdict(
                level=SecurityRiskLevel.HIGH_RISK,
                stage="1A",
                reason_codes=tuple(dict.fromkeys(reasons)),
                should_drop_silently=drop_silently,
                sanitized_text=None,
                input_sha256=_hash_text_safely(text) if text else None,
            )

        if normalized_kind == "text":
            raw_text = text or ""
            input_hash = _hash_text_safely(raw_text)

            nfkc_text = unicodedata.normalize("NFKC", raw_text)
            cleaned_text = ZERO_WIDTH_BIDI_REGEX.sub("", nfkc_text)
            if cleaned_text != nfkc_text:
                reasons.append("CONTROL_CHARS_STRIPPED")
                moderate = True

            cleaned_text = "".join(
                ch for ch in cleaned_text if ch in {"\n", "\t"} or ord(ch) >= 0x20
            ).strip()

            if len(cleaned_text) > self.max_text_chars:
                reasons.append("TEXT_TOO_LONG")
                high_risk = True
            elif len(cleaned_text) > self.soft_text_chars:
                reasons.append("SOFT_LENGTH_LIMIT")
                moderate = True

            if any(pat.search(cleaned_text) for pat in PROMPT_INJECTION_PATTERNS):
                reasons.append("PROMPT_INJECTION")
                high_risk = True

            for code, pat in EXPLOIT_PAYLOAD_PATTERNS:
                if pat.search(cleaned_text):
                    reasons.append(code)
                    high_risk = True

            url_count = len(URL_REGEX.findall(cleaned_text))
            if url_count > self.max_urls:
                reasons.append("EXCESSIVE_URLS")
                high_risk = True
            elif url_count > 0:
                reasons.append("URLS_PRESENT")
                moderate = True

            if len(cleaned_text) >= 12 and _symbol_ratio(cleaned_text) > self.max_symbol_ratio:
                reasons.append("HIGH_SYMBOL_RATIO")
                high_risk = True

            level = (
                SecurityRiskLevel.HIGH_RISK
                if high_risk
                else (SecurityRiskLevel.MODERATE if moderate else SecurityRiskLevel.SAFE)
            )
            return SecurityVerdict(
                level=level,
                stage="1A",
                reason_codes=tuple(dict.fromkeys(reasons)),
                should_drop_silently=drop_silently,
                sanitized_text=None if high_risk else cleaned_text,
                input_sha256=input_hash,
            )

        if media_mime:
            try:
                validate_media_payload(
                    content_type=media_mime,
                    content_length=media_size_bytes,
                    duration_seconds=media_duration_sec,
                    allowed_types=ALLOWED_AUDIO_MIME_TYPES,
                    max_size_bytes=self.max_audio_bytes,
                    max_duration_seconds=self.max_audio_duration_seconds,
                )
            except MediaValidationError as exc:
                msg = str(exc).lower()
                if "duration" in msg:
                    reasons.append("MEDIA_DURATION_EXCEEDED")
                else:
                    reasons.append("MEDIA_POLICY_VIOLATION")
                high_risk = True

        if media_duration_sec is None:
            reasons.append("AUDIO_DURATION_UNKNOWN")
            moderate = True
        elif media_duration_sec > self.soft_audio_duration_seconds and not high_risk:
            reasons.append("LONG_AUDIO_DURATION")
            moderate = True

        level = (
            SecurityRiskLevel.HIGH_RISK
            if high_risk
            else (SecurityRiskLevel.MODERATE if moderate else SecurityRiskLevel.SAFE)
        )
        return SecurityVerdict(
            level=level,
            stage="1A",
            reason_codes=tuple(dict.fromkeys(reasons)),
            should_drop_silently=drop_silently,
            sanitized_text=None,
            input_sha256=None,
        )
