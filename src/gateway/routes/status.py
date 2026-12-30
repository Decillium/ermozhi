"""HMAC-verified, append-only Meta WhatsApp delivery status webhook route."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status

from src.gateway.deps import AppDependencies, get_deps
from src.platform.security import (
    InvalidIdentityError,
    SecurityConfigurationError,
    SignatureVerificationError,
    UnsafeKeyError,
    compute_participant_ref,
    resolve_delivery_target,
    validate_safe_key,
    verify_meta_signature,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/channels", tags=["Delivery Status"])


@router.post("/meta-whatsapp/status", status_code=status.HTTP_200_OK)
async def meta_delivery_status_callback(
    request: Request,
    x_hub_signature_256: str | None = Header(None, alias="X-Hub-Signature-256"),
    deps: AppDependencies = Depends(get_deps),  # noqa: B008
) -> dict[str, int | str]:
    """Ingest signed Meta delivery status transitions (`sent -> delivered -> read -> failed`)."""
    raw_body = await request.body()

    # Fail-closed HMAC-SHA256 verification (matches /webhook)
    try:
        verify_meta_signature(
            raw_body=raw_body,
            signature_header=x_hub_signature_256,
            app_secret=deps.settings.meta_app_secret,
            raise_on_failure=True,
        )
    except (SignatureVerificationError, SecurityConfigurationError) as exc:
        logger.warning("Meta status webhook signature rejected (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: invalid or missing webhook signature.",
        ) from exc

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Status payload must be a JSON object.",
        )

    recorded = 0
    rejected = 0
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return {"status": "acknowledged", "recorded_transitions": 0, "rejected": 0}

    for entry in entries:
        if not isinstance(entry, dict):
            continue
        changes = entry.get("changes")
        if not isinstance(changes, list):
            continue
        for change in changes:
            if not isinstance(change, dict):
                continue
            value = change.get("value")
            if not isinstance(value, dict):
                continue
            statuses = value.get("statuses")
            if not isinstance(statuses, list):
                continue

            for st in statuses:
                if not isinstance(st, dict):
                    continue
                raw_wamid = str(st.get("id") or "")
                try:
                    wamid = validate_safe_key(raw_wamid, field_name="wamid")
                except UnsafeKeyError:
                    rejected += 1
                    logger.warning("Rejected status callback with unsafe wamid.")
                    continue

                # Hash recipient identity; never persist raw BSUID or phone number
                participant_ref = "unknown"
                try:
                    target = resolve_delivery_target(
                        from_user_id=(
                            str(st["recipient_user_id"]) if st.get("recipient_user_id") else None
                        ),
                        from_phone=str(st["recipient_id"]) if st.get("recipient_id") else None,
                    )
                    participant_ref = compute_participant_ref(target, deps.hmac_key)
                except InvalidIdentityError:
                    participant_ref = "unknown"

                raw_ts = st.get("timestamp")
                try:
                    if raw_ts is not None:
                        ts_val = float(raw_ts)
                        occurred_at = (
                            datetime.fromtimestamp(ts_val, tz=UTC).isoformat()
                            if ts_val < 1e12
                            else datetime.fromtimestamp(ts_val / 1000.0, tz=UTC).isoformat()
                        )
                    else:
                        occurred_at = datetime.now(UTC).isoformat()
                except (TypeError, ValueError, OSError):
                    occurred_at = datetime.now(UTC).isoformat()

                errors = st.get("errors")
                error_code: str | None = None
                if isinstance(errors, list) and errors and isinstance(errors[0], dict):
                    error_code = str(errors[0].get("code", ""))[:32] or None

                await deps.status_store.append_transition(
                    wamid,
                    participant_ref,
                    status=str(st.get("status") or "unknown"),
                    occurred_at=occurred_at,
                    error_code=error_code,
                )
                recorded += 1

    logger.info(
        "Processed Meta delivery status callback: recorded=%d rejected=%d.",
        recorded,
        rejected,
    )
    return {
        "status": "acknowledged",
        "recorded_transitions": recorded,
        "rejected": rejected,
    }
