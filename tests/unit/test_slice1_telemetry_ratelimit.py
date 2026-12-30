"""Unit tests for root-handler PII/BSUID/secret masking and bounded LRU rate limiter."""

from __future__ import annotations

import io
import json
import logging

from src.gateway.middleware.rate_limit import RateLimiter
from src.platform.telemetry import (
    TelemetryManager,
    mask_bsuid,
    mask_secrets_in_text,
)


def test_root_handler_logging_works_for_child_loggers_and_masks_all_pii() -> None:
    root = logging.getLogger()
    old_handlers = list(root.handlers)
    old_level = root.level
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    root.handlers = [handler]

    try:
        TelemetryManager.configure_logging(logging.INFO, json_logs=True)
        # Re-configuring must be idempotent (no duplicate filters)
        TelemetryManager.configure_logging(logging.INFO, json_logs=True)
        assert len(handler.filters) == 2

        token = TelemetryManager.set_trace_context(
            correlation_id="corr_abc123",
            message_id="msg_xyz789",
            participant_ref="p_hash_001",
        )
        child = logging.getLogger("ermozhi.child.test")
        child.info(
            "Msg from +919876543210 bsuid=IN.40731866125599102847 "
            "Authorization=Bearer super_secret_token_12345 api_key=AIzaSySecretKeyValue123456 "
            "tok=EAAGm0PX4ZCps123456789",
            extra={"app_secret": "never_print_me", "user_phone": "9876543210"},
        )
        TelemetryManager.reset_trace_context(token)

        # Child logger outside trace context still formats cleanly (no ValueError!)
        other_child = logging.getLogger("uvicorn.access")
        other_child.warning("No trace context here")
    finally:
        root.handlers = old_handlers
        root.setLevel(old_level)

    lines = [line for line in stream.getvalue().splitlines() if line.strip()]
    assert len(lines) == 2

    first = json.loads(lines[0])
    assert first["correlation_id"] == "corr_abc123"
    assert first["message_id"] == "msg_xyz789"
    assert first["participant_ref"] == "p_hash_001"
    assert "+919876543210" not in first["msg"]
    assert "+91XXXXXX3210" in first["msg"]
    assert "IN.40731866125599102847" not in first["msg"]
    assert "IN.***2847" in first["msg"]
    assert "super_secret_token_12345" not in first["msg"]
    assert "AIzaSySecretKeyValue123456" not in first["msg"]
    assert "EAAGm0PX4ZCps123456789" not in first["msg"]
    assert "[REDACTED_SECRET]" in first["msg"]

    second = json.loads(lines[1])
    assert second["correlation_id"] == "-"
    assert second["message_id"] == "-"
    assert second["msg"] == "No trace context here"


def test_mask_bsuid_and_secrets_helpers() -> None:
    assert mask_bsuid("user=US.13491208655302741918") == "user=US.***1918"
    assert "[REDACTED_SECRET]" in mask_secrets_in_text("Authorization: Bearer abcdef123456789")
    assert "my_pass" not in mask_secrets_in_text("password=my_pass")


def test_bounded_lru_rate_limiter_evicts_oldest_key() -> None:
    limiter = RateLimiter(max_requests=2, window_seconds=60, max_keys=3)

    assert limiter.is_allowed("k1")[0] is True
    assert limiter.is_allowed("k2")[0] is True
    assert limiter.is_allowed("k3")[0] is True
    assert limiter.tracked_key_count() == 3

    # Touch k1 so k2 becomes the least-recently-used key
    assert limiter.is_allowed("k1")[0] is True
    assert limiter.usage_ratio("k1") == 1.0
    assert limiter.is_allowed("k1")[0] is False

    # Adding k4 must evict k2 and keep tracked_key_count bounded at 3
    assert limiter.is_allowed("k4")[0] is True
    assert limiter.tracked_key_count() == 3
    assert limiter.usage_ratio("k2") == 0.0
    assert limiter.usage_ratio("k1") == 1.0
    assert limiter.usage_ratio("k3") == 0.5
    assert limiter.usage_ratio("k4") == 0.5
