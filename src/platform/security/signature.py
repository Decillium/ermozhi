"""Webhook signature verification helpers (fail-closed HMAC-SHA256)."""

from __future__ import annotations

import hashlib
import hmac


class SecurityError(Exception):
    """Base exception for platform security errors."""


class SignatureVerificationError(SecurityError):
    """Raised when webhook signature verification fails."""


class SecurityConfigurationError(SecurityError):
    """Raised when required security credentials (keys, tokens) are missing."""


def verify_meta_signature(
    raw_body: bytes,
    signature_header: str | None,
    app_secret: str,
    raise_on_failure: bool = True,
) -> bool:
    """Verify Meta WhatsApp Cloud API HMAC-SHA256 signature (`X-Hub-Signature-256`).

    Fail-closed: raises `SecurityConfigurationError` if `app_secret` is empty,
    and returns `False` or raises `SignatureVerificationError` on missing/invalid header.
    """
    if not app_secret or not app_secret.strip():
        raise SecurityConfigurationError("Meta app secret must be configured; fail-closed.")

    if not signature_header or not signature_header.strip():
        if raise_on_failure:
            raise SignatureVerificationError("Missing X-Hub-Signature-256 header.")
        return False

    sig_header = signature_header.strip()
    if not sig_header.startswith("sha256="):
        if raise_on_failure:
            raise SignatureVerificationError("Invalid signature format. Expected 'sha256=<hash>'.")
        return False

    actual_sig = sig_header[len("sha256=") :].strip().lower()
    expected_sig = hmac.new(
        key=app_secret.encode("utf-8"),
        msg=raw_body,
        digestmod=hashlib.sha256,
    ).hexdigest()

    is_valid = hmac.compare_digest(expected_sig, actual_sig)

    if not is_valid and raise_on_failure:
        raise SignatureVerificationError("Meta HMAC-SHA256 signature verification failed.")

    return is_valid


def verify_meta_verify_token(
    provided_token: str | None,
    expected_token: str,
    hub_mode: str | None = "subscribe",
) -> bool:
    """Verify Meta webhook GET handshake token using constant-time comparison."""
    if not expected_token or not expected_token.strip():
        raise SecurityConfigurationError("Meta verify token must be configured; fail-closed.")
    if hub_mode != "subscribe" or not provided_token:
        return False
    return hmac.compare_digest(expected_token.strip(), provided_token.strip())
