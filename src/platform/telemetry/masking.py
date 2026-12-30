"""PII, BSUID, and secret redaction utilities and root-safe logging filter."""

from __future__ import annotations

import logging
import re
from typing import Any

# Indian / E.164 mobile phone patterns (+91 9876543210, 9876543210, etc.)
PHONE_REGEX: re.Pattern[str] = re.compile(r"(\+?91[\s-]?)?([6-9]\d{9})")
# Meta 2026 Business-Scoped User IDs (e.g. IN.40731866125599102847, US.13491208655302741918)
BSUID_LOG_REGEX: re.Pattern[str] = re.compile(r"\b([A-Z]{2}\.[A-Za-z0-9]{10,128})\b")
# Common secret token formats appearing inline in log strings
BEARER_TOKEN_REGEX: re.Pattern[str] = re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}")
META_TOKEN_REGEX: re.Pattern[str] = re.compile(r"\bEAA[A-Za-z0-9_-]{12,}\b")
GOOGLE_KEY_REGEX: re.Pattern[str] = re.compile(r"\bAIza[0-9A-Za-z_-]{16,}\b")
KV_SECRET_REGEX: re.Pattern[str] = re.compile(
    r"(?i)\b(access_token|auth_token|api[-_]?key|app_secret|client_secret|password|secret|x-hub-signature-256)\s*([=:])\s*([^\s,;'\"]+)"
)

SECRET_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "auth_token",
        "token",
        "app_secret",
        "api_key",
        "secret",
        "key",
        "password",
        "authorization",
        "x-hub-signature-256",
        "signature",
        "hmac_key",
        "encryption_key",
        "private_key",
    }
)
PHONE_KEYS: frozenset[str] = frozenset(
    {
        "to",
        "from",
        "participant_ref",
        "phone",
        "phone_number",
        "sender",
        "recipient",
        "recipient_id",
        "wa_id",
    }
)
BSUID_KEYS: frozenset[str] = frozenset(
    {
        "user_id",
        "from_user_id",
        "recipient_user_id",
        "parent_user_id",
        "from_parent_user_id",
        "bsuid",
    }
)

# Standard LogRecord attributes that must not be treated as user `extra` fields
_STANDARD_RECORD_ATTRS: frozenset[str] = frozenset(
    {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "taskName",
        "message",
        "asctime",
        "correlation_id",
        "message_id",
        "participant_ref",
    }
)


def mask_phone_number(phone_str: str) -> str:
    """Mask phone numbers preserving optional country prefix and last 4 digits."""
    if not phone_str or not isinstance(phone_str, str):
        return phone_str

    clean = phone_str.strip().replace("whatsapp:", "")

    def _repl(match: re.Match[str]) -> str:
        prefix = match.group(1) or ""
        digits = match.group(2)
        masked_digits = "X" * (len(digits) - 4) + digits[-4:]
        return f"{prefix}{masked_digits}"

    return PHONE_REGEX.sub(_repl, clean)


def mask_bsuid(text: str) -> str:
    """Mask Meta BSUIDs preserving the 2-letter country prefix and last 4 chars."""
    if not text or not isinstance(text, str):
        return text

    def _repl(match: re.Match[str]) -> str:
        raw = match.group(1)
        country, rest = raw.split(".", 1)
        suffix = rest[-4:] if len(rest) > 4 else ""
        return f"{country}.***{suffix}"

    return BSUID_LOG_REGEX.sub(_repl, text)


def mask_secrets_in_text(text: str) -> str:
    """Redact bearer tokens, Meta/Google API keys, and key=value secrets in free text."""
    if not text or not isinstance(text, str):
        return text

    masked = BEARER_TOKEN_REGEX.sub(r"\1[REDACTED_SECRET]", text)
    masked = META_TOKEN_REGEX.sub("[REDACTED_SECRET]", masked)
    masked = GOOGLE_KEY_REGEX.sub("[REDACTED_SECRET]", masked)
    masked = KV_SECRET_REGEX.sub(r"\1\2[REDACTED_SECRET]", masked)
    return masked


def sanitize_log_text(text: str) -> str:
    """Apply secret, BSUID, and phone redaction to a log message string."""
    if not isinstance(text, str):
        return str(text)
    masked = mask_secrets_in_text(text)
    masked = mask_bsuid(masked)
    return mask_phone_number(masked)


def mask_sensitive_payload(obj: Any) -> Any:
    """Recursively mask sensitive tokens, BSUIDs, phone numbers, and raw bytes."""
    if isinstance(obj, dict):
        masked_dict: dict[Any, Any] = {}
        for key, value in obj.items():
            key_lower = str(key).lower()
            if any(secret in key_lower for secret in SECRET_KEYS):
                masked_dict[key] = "[REDACTED_SECRET]"
            elif key_lower in BSUID_KEYS and isinstance(value, str):
                masked_dict[key] = mask_bsuid(value)
            elif any(phone in key_lower for phone in PHONE_KEYS) and isinstance(value, str):
                masked_dict[key] = mask_phone_number(value)
            elif isinstance(value, bytes):
                masked_dict[key] = f"<bytes len={len(value)}>"
            else:
                masked_dict[key] = mask_sensitive_payload(value)
        return masked_dict

    if isinstance(obj, list):
        return [mask_sensitive_payload(item) for item in obj]

    if isinstance(obj, tuple):
        return tuple(mask_sensitive_payload(item) for item in obj)

    if isinstance(obj, str):
        return sanitize_log_text(obj)

    if isinstance(obj, bytes):
        return f"<bytes len={len(obj)}>"

    return obj


class PIIMaskingFilter(logging.Filter):
    """Logging filter sanitizing `msg`, `args`, and `extra` attributes across all loggers."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = sanitize_log_text(record.msg)

        if record.args:
            if isinstance(record.args, dict):
                record.args = mask_sensitive_payload(record.args)
            elif isinstance(record.args, tuple):
                record.args = tuple(mask_sensitive_payload(arg) for arg in record.args)

        for attr_name in list(record.__dict__.keys()):
            if attr_name in _STANDARD_RECORD_ATTRS:
                continue
            attr_lower = attr_name.lower()
            attr_val = record.__dict__[attr_name]
            if any(secret in attr_lower for secret in SECRET_KEYS):
                record.__dict__[attr_name] = "[REDACTED_SECRET]"
            elif attr_lower in BSUID_KEYS and isinstance(attr_val, str):
                record.__dict__[attr_name] = mask_bsuid(attr_val)
            elif any(phone in attr_lower for phone in PHONE_KEYS) and isinstance(attr_val, str):
                record.__dict__[attr_name] = mask_phone_number(attr_val)
            elif isinstance(attr_val, (str, bytes, dict, list, tuple)):
                record.__dict__[attr_name] = mask_sensitive_payload(attr_val)

        return True
