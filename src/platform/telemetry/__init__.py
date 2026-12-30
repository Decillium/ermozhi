"""Platform telemetry exports: PII/BSUID/secret masking and root-safe tracing."""

from src.platform.telemetry.masking import (
    PIIMaskingFilter,
    mask_bsuid,
    mask_phone_number,
    mask_secrets_in_text,
    mask_sensitive_payload,
    sanitize_log_text,
)
from src.platform.telemetry.tracer import (
    ContextCorrelationFilter,
    StructuredJsonFormatter,
    TelemetryManager,
    correlation_ctx,
)

__all__ = [
    "ContextCorrelationFilter",
    "PIIMaskingFilter",
    "StructuredJsonFormatter",
    "TelemetryManager",
    "correlation_ctx",
    "mask_bsuid",
    "mask_phone_number",
    "mask_secrets_in_text",
    "mask_sensitive_payload",
    "sanitize_log_text",
]
