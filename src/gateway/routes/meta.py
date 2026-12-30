"""Hardened Meta WhatsApp Cloud API webhook routes (BSUID, Stage 1A, encrypted queue)."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, PlainTextResponse

from src.contracts.v1 import (
    EventEnvelope,
    InboundInput,
    SecurityRiskLevel,
    WorkItemEnvelope,
)
from src.gateway.deps import AppDependencies, get_deps
from src.platform.azure_storage import BlobPathBuilder
from src.platform.security import (
    InvalidIdentityError,
    SecurityConfigurationError,
    SignatureVerificationError,
    UnsafeKeyError,
    build_conversation_ref,
    build_target_aad,
    compute_participant_ref,
    resolve_delivery_target,
    validate_safe_key,
    verify_meta_signature,
    verify_meta_verify_token,
)
from src.platform.telemetry import TelemetryManager

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/channels/meta-whatsapp", tags=["Meta WhatsApp"])


def _contact_for_message(
    msg: dict[str, Any],
    contacts: list[dict[str, Any]],
) -> dict[str, Any]:
    """Match a message to its corresponding `contacts[]` entry by BSUID or wa_id."""
    from_user_id = msg.get("from_user_id")
    from_phone = msg.get("from")
    for contact in contacts:
        if from_user_id and contact.get("user_id") == from_user_id:
            return contact
        if from_phone and contact.get("wa_id") == from_phone:
            return contact
    return contacts[0] if contacts else {}


def _build_inbound_input(msg: dict[str, Any]) -> InboundInput:
    """Normalize Meta message block into canonical `InboundInput`."""
    msg_type = str(msg.get("type") or "unknown").strip().lower()
    if msg_type == "text":
        text_obj = msg.get("text")
        text_body = str(text_obj.get("body", "")) if isinstance(text_obj, dict) else ""
        return InboundInput(kind="text", text=text_body)
    if msg_type == "audio":
        audio_obj = msg.get("audio")
        audio = audio_obj if isinstance(audio_obj, dict) else {}
        media_id = str(audio.get("id", "")).strip() or None
        mime_type = str(audio.get("mime_type", "audio/ogg")).strip()
        raw_duration = audio.get("duration")
        duration = float(raw_duration) if raw_duration is not None else None
        return InboundInput(
            kind="audio",
            media_id=media_id,
            media_content_type=mime_type,
            media_duration_seconds=duration,
        )
    return InboundInput(kind=msg_type, text=None)


@router.get("/webhook")
async def verify_webhook_handshake(
    hub_mode: str | None = Query(None, alias="hub.mode"),
    hub_verify_token: str | None = Query(None, alias="hub.verify_token"),
    hub_challenge: str | None = Query(None, alias="hub.challenge"),
    deps: AppDependencies = Depends(get_deps),  # noqa: B008
) -> PlainTextResponse:
    """Verify Meta webhook subscription handshake (fail-closed, constant-time compare)."""
    try:
        valid = verify_meta_verify_token(
            provided_token=hub_verify_token,
            expected_token=deps.settings.meta_verify_token,
            hub_mode=hub_mode,
        )
    except SecurityConfigurationError as exc:
        logger.error("Meta verify token is not configured.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook verification not configured.",
        ) from exc

    if not valid:
        logger.warning("Meta webhook verification handshake rejected.")
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Verification token mismatch or invalid mode.",
        )

    logger.info("Meta webhook verification handshake succeeded.")
    return PlainTextResponse(content=hub_challenge or "", status_code=status.HTTP_200_OK)


@router.post("/webhook")
async def receive_meta_webhook(
    request: Request,
    x_hub_signature_256: str | None = Header(None, alias="X-Hub-Signature-256"),
    deps: AppDependencies = Depends(get_deps),  # noqa: B008
) -> JSONResponse:
    """Verify signature, run Stage 1A gate, atomically dedup, encrypt target, and enqueue."""
    raw_body = await request.body()

    # 1. Fail-closed HMAC-SHA256 verification (zero fallback secrets, zero raw body logging)
    try:
        verify_meta_signature(
            raw_body=raw_body,
            signature_header=x_hub_signature_256,
            app_secret=deps.settings.meta_app_secret,
            raise_on_failure=True,
        )
    except (SignatureVerificationError, SecurityConfigurationError) as exc:
        logger.warning("Meta webhook signature rejected (%s).", type(exc).__name__)
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Forbidden: invalid or missing webhook signature.",
        ) from exc

    # 2. Parse JSON payload
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("Malformed JSON received on Meta webhook.")
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc

    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook payload must be a JSON object.",
        )

    accepted = 0
    duplicates = 0
    dropped_spam = 0
    rejected_invalid = 0
    trace_ctx = TelemetryManager.get_trace_context()
    correlation_id = trace_ctx.get("correlation_id", f"corr_{uuid.uuid4().hex[:12]}")

    # 3. Iterate ALL entries -> changes -> messages (fixes batched webhook drop)
    entries = payload.get("entry")
    if not isinstance(entries, list):
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content={
                "status": "NO_ENTRY",
                "accepted": 0,
                "duplicates": 0,
                "dropped_spam": 0,
            },
        )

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
            messages = value.get("messages")
            if not isinstance(messages, list) or not messages:
                continue
            raw_contacts = value.get("contacts")
            contacts = (
                [c for c in raw_contacts if isinstance(c, dict)]
                if isinstance(raw_contacts, list)
                else []
            )

            for msg in messages:
                if not isinstance(msg, dict):
                    continue

                # 3a. Validate provider message ID (blocks path traversal / table key injection)
                raw_wamid = str(msg.get("id") or "")
                try:
                    provider_msg_id = validate_safe_key(raw_wamid, field_name="provider_message_id")
                except UnsafeKeyError:
                    rejected_invalid += 1
                    logger.warning("Rejected inbound message with unsafe provider_message_id.")
                    continue

                # 3b. Resolve BSUID (preferred) or E.164 phone -> keyed HMAC participant_ref
                contact = _contact_for_message(msg, contacts)
                try:
                    target = resolve_delivery_target(
                        from_user_id=(
                            str(msg["from_user_id"]) if msg.get("from_user_id") else None
                        ),
                        contact_user_id=(
                            str(contact["user_id"]) if contact.get("user_id") else None
                        ),
                        from_phone=str(msg["from"]) if msg.get("from") else None,
                        contact_wa_id=str(contact["wa_id"]) if contact.get("wa_id") else None,
                    )
                except InvalidIdentityError:
                    rejected_invalid += 1
                    logger.warning("Rejected inbound message with missing/invalid identity.")
                    continue

                participant_ref = compute_participant_ref(target, deps.hmac_key)
                conversation_ref = build_conversation_ref(participant_ref)
                inbound_input = _build_inbound_input(msg)

                # 3c. Bounded LRU rate limiting keyed ONLY by participant_ref (never raw PII)
                allowed, _, _ = deps.rate_limiter.is_allowed(participant_ref)
                rate_ratio = deps.rate_limiter.usage_ratio(participant_ref)

                # 3d. Stage 1A zero-LLM deterministic security gate
                verdict = deps.security_gate.evaluate_inbound(
                    kind=inbound_input.kind,
                    text=inbound_input.text,
                    participant_ref=participant_ref,
                    media_mime=inbound_input.media_content_type,
                    media_duration_sec=inbound_input.media_duration_seconds,
                    rate_ratio=rate_ratio,
                    is_rate_limited=not allowed,
                )
                if verdict.should_drop_silently:
                    dropped_spam += 1
                    logger.warning(
                        "Silently dropped message (reasons=%s, participant_ref=%s).",
                        ",".join(verdict.reason_codes),
                        participant_ref,
                    )
                    continue

                # 3e. Atomic deduplication claim (Table Storage create_entity)
                now = datetime.now(UTC)
                now_iso = now.isoformat()
                message_id = f"msg_{uuid.uuid4().hex[:16]}"
                event_id = f"evt_{uuid.uuid4().hex[:16]}"

                is_new, _ = await deps.dedup_store.try_claim(
                    "meta_whatsapp",
                    provider_msg_id,
                    message_id=message_id,
                    event_id=event_id,
                    participant_ref=participant_ref,
                    received_at=now_iso,
                )
                if not is_new:
                    duplicates += 1
                    logger.info("Suppressed duplicate webhook message_id=%s.", provider_msg_id)
                    continue

                # 3f. AES-256-GCM encrypt ephemeral delivery target (queue-only, never Blob/Table!)
                aad = build_target_aad(message_id, participant_ref, conversation_ref)
                encrypted_target = deps.target_cipher.encrypt(target, aad=aad)

                # Never retain raw malicious text on HIGH_RISK events
                safe_input = (
                    InboundInput(
                        kind=inbound_input.kind,
                        text=None,
                        media_id=inbound_input.media_id,
                        media_content_type=inbound_input.media_content_type,
                        media_duration_seconds=inbound_input.media_duration_seconds,
                    )
                    if verdict.level == SecurityRiskLevel.HIGH_RISK
                    else inbound_input
                )

                # 3g. Persist redacted EventEnvelope to immutable audit Blob container
                audit_payload: dict[str, Any] = {
                    "channel": "whatsapp",
                    "provider": "meta_whatsapp",
                    "input_kind": safe_input.kind,
                    "media_id": safe_input.media_id,
                    "media_content_type": safe_input.media_content_type,
                    "stage_1a_verdict": verdict.model_dump(mode="json", exclude={"sanitized_text"}),
                }
                event_envelope = EventEnvelope(
                    event_id=event_id,
                    event_type="InboundMessageAccepted",
                    message_id=message_id,
                    conversation_id=conversation_ref,
                    correlation_id=correlation_id,
                    participant_ref=participant_ref,
                    occurred_at=now_iso,
                    payload=audit_payload,
                )
                audit_path = BlobPathBuilder.audit_event_path(now, message_id)
                await deps.object_store.put_json(
                    deps.settings.blob_container_audit,
                    audit_path,
                    event_envelope.model_dump(mode="json"),
                )

                # 3h. Enqueue typed WorkItemEnvelope (containing encrypted_target)
                work_item = WorkItemEnvelope(
                    message_id=message_id,
                    event_id=event_id,
                    provider="meta_whatsapp",
                    provider_message_id=provider_msg_id,
                    channel="whatsapp",
                    participant_ref=participant_ref,
                    conversation_ref=conversation_ref,
                    correlation_id=correlation_id,
                    received_at=now,
                    locale_hint=deps.policy.default_locale,
                    input=safe_input,
                    encrypted_target=encrypted_target,
                    stage_1a_verdict=verdict,
                )
                await deps.work_queue.enqueue(work_item)
                accepted += 1

    return JSONResponse(
        status_code=status.HTTP_200_OK,
        content={
            "status": "PROCESSED",
            "accepted": accepted,
            "duplicates": duplicates,
            "dropped_spam": dropped_spam,
            "rejected_invalid": rejected_invalid,
        },
    )
