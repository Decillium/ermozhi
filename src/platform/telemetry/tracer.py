"""Structured JSON logging, root-handler correlation filters, and ContextVar propagation."""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any

from src.platform.telemetry.masking import PIIMaskingFilter

# Context variable for distributed tracing correlation
correlation_ctx: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar(
    "correlation_ctx",
    default=None,
)

DEFAULT_TEXT_FORMAT = (
    "%(asctime)s [%(levelname)s] [%(name)s] "
    "[corr=%(correlation_id)s msg=%(message_id)s] %(message)s"
)


class ContextCorrelationFilter(logging.Filter):
    """Inject correlation metadata into every log record (including child loggers)."""

    def filter(self, record: logging.LogRecord) -> bool:
        ctx = correlation_ctx.get() or {}
        record.correlation_id = ctx.get("correlation_id", "-")
        record.message_id = ctx.get("message_id", "-")
        record.participant_ref = ctx.get("participant_ref", "-")
        return True


class StructuredJsonFormatter(logging.Formatter):
    """Single-line JSON log formatter for Azure Log Analytics / Application Insights."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, tz=UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "correlation_id": getattr(record, "correlation_id", "-"),
            "message_id": getattr(record, "message_id", "-"),
            "participant_ref": getattr(record, "participant_ref", "-"),
            "msg": record.getMessage(),
        }
        if record.exc_info:
            payload["exc_info"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class TelemetryManager:
    """Centralized startup logging & correlation context helper."""

    @classmethod
    def set_trace_context(
        cls,
        correlation_id: str,
        message_id: str | None = None,
        provider_message_id: str | None = None,
        participant_ref: str | None = None,
    ) -> contextvars.Token[dict[str, str] | None]:
        """Set active correlation context and return reset token for safe cleanup."""
        ctx: dict[str, str] = {
            "correlation_id": correlation_id,
            "message_id": message_id or "-",
            "provider_message_id": provider_message_id or "-",
            "participant_ref": participant_ref or "-",
        }
        return correlation_ctx.set(ctx)

    @classmethod
    def reset_trace_context(cls, token: contextvars.Token[dict[str, str] | None]) -> None:
        """Restore previous correlation context using its ContextVar token."""
        correlation_ctx.reset(token)

    @classmethod
    def get_trace_context(cls) -> dict[str, str]:
        """Get the active correlation context dict."""
        return dict(correlation_ctx.get() or {})

    @classmethod
    def clear_trace_context(cls) -> None:
        """Reset the active correlation context to empty."""
        correlation_ctx.set(None)

    @classmethod
    def _ensure_handler_filters(cls, handler: logging.Handler) -> None:
        """Attach correlation and PII-masking filters directly to a handler once."""
        if not any(isinstance(f, ContextCorrelationFilter) for f in handler.filters):
            handler.addFilter(ContextCorrelationFilter())
        if not any(isinstance(f, PIIMaskingFilter) for f in handler.filters):
            handler.addFilter(PIIMaskingFilter())

    @classmethod
    def configure_logging(
        cls,
        log_level: int | str = logging.INFO,
        *,
        json_logs: bool = False,
    ) -> None:
        """Configure root logging handlers with correlation + PII filters.

        Filters are attached directly to **root handlers** (not individual loggers),
        so child loggers (`uvicorn`, `fastapi`, `httpx`, `MetaWhatsAppGateway`, etc.)
        always receive `correlation_id`, `message_id`, and `participant_ref` without
        raising formatting `ValueError` exceptions, and all messages pass PII masking.
        """
        root_logger = logging.getLogger()
        if isinstance(log_level, str):
            numeric_level = getattr(logging, log_level.upper(), logging.INFO)
        else:
            numeric_level = log_level
        root_logger.setLevel(numeric_level)

        if not root_logger.handlers:
            stream_handler = logging.StreamHandler(sys.stdout)
            root_logger.addHandler(stream_handler)

        formatter: logging.Formatter = (
            StructuredJsonFormatter() if json_logs else logging.Formatter(DEFAULT_TEXT_FORMAT)
        )

        for handler in root_logger.handlers:
            handler.setFormatter(formatter)
            cls._ensure_handler_filters(handler)
