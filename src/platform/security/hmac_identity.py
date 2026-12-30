"""Privacy-first Meta 2026 BSUID + E.164 resolution and keyed HMAC-SHA256 identity hashing."""

from __future__ import annotations

import hashlib
import hmac
import re

from src.contracts.v1.common import BSUID_PATTERN, E164_DIGITS_PATTERN, DeliveryTarget
from src.platform.security.signature import SecurityError

PARTICIPANT_REF_HEX_LENGTH = 32
MIN_HMAC_KEY_BYTES = 16


class InvalidIdentityError(SecurityError):
    """Raised when neither a valid Meta BSUID nor an E.164 phone number can be resolved."""


def is_valid_bsuid(candidate: str | None) -> bool:
    """Return True if `candidate` matches Meta's Business-Scoped User ID format."""
    if not candidate or not isinstance(candidate, str):
        return False
    return BSUID_PATTERN.fullmatch(candidate.strip()) is not None


def normalize_e164_phone(raw_phone: str | None) -> str | None:
    """Normalize a WhatsApp phone number to E.164 digits (without leading '+').

    Returns None if the input is missing or not a valid E.164 digit sequence.
    """
    if not raw_phone or not isinstance(raw_phone, str):
        return None
    cleaned = raw_phone.strip()
    if cleaned.lower().startswith("whatsapp:"):
        cleaned = cleaned[len("whatsapp:") :].strip()
    cleaned = re.sub(r"[\s+\-()]", "", cleaned)
    if E164_DIGITS_PATTERN.fullmatch(cleaned):
        return cleaned
    return None


def resolve_delivery_target(
    *,
    from_user_id: str | None = None,
    contact_user_id: str | None = None,
    from_phone: str | None = None,
    contact_wa_id: str | None = None,
) -> DeliveryTarget:
    """Resolve outbound delivery target from Meta webhook fields, preferring BSUID."""
    for raw_bsuid in (from_user_id, contact_user_id):
        if raw_bsuid and is_valid_bsuid(raw_bsuid):
            return DeliveryTarget(kind="bsuid", value=raw_bsuid.strip())

    for raw_phone in (from_phone, contact_wa_id):
        normalized = normalize_e164_phone(raw_phone)
        if normalized is not None:
            return DeliveryTarget(kind="phone", value=normalized)

    raise InvalidIdentityError(
        "Could not resolve a valid Meta BSUID or E.164 phone number from inbound payload."
    )


def compute_participant_ref(target: DeliveryTarget, hmac_key: bytes) -> str:
    """Compute keyed HMAC-SHA256 pseudonymous `participant_ref` pinned to target identity."""
    if len(hmac_key) < MIN_HMAC_KEY_BYTES:
        raise InvalidIdentityError(
            f"HMAC identity key must be at least {MIN_HMAC_KEY_BYTES} bytes."
        )
    canonical_key = f"{target.kind}:{target.value}".encode()
    digest = hmac.new(hmac_key, canonical_key, hashlib.sha256).hexdigest()
    return digest[:PARTICIPANT_REF_HEX_LENGTH]


def build_conversation_ref(participant_ref: str) -> str:
    """Derive pseudonymous conversation reference from `participant_ref`."""
    return f"conv_{participant_ref}"
