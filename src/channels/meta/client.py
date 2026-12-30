"""Async Meta WhatsApp Cloud API client v2 (Media API + 2026 BSUID exclusivity)."""

from __future__ import annotations

import asyncio
import datetime
import logging
import random
import re
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from src.contracts.v1 import DeliveryTarget
from src.data.ingestion.adapters import parse_retry_after
from src.platform.security import (
    MAX_MEDIA_SIZE_BYTES,
    stream_media_with_cap,
    validate_media_payload,
    validate_safe_key,
)

logger = logging.getLogger(__name__)


class MetaDeliveryError(Exception):
    """Exception raised for Meta Graph API delivery or media failures."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


def _recipient_payload(target: DeliveryTarget) -> dict[str, str]:
    """Enforce Meta 2026 mutual exclusivity: `recipient` for BSUID, `to` for E.164."""
    if target.kind == "bsuid":
        return {"recipient": target.value}
    return {"to": target.value}


class MetaWhatsAppClient:
    """Async Meta WhatsApp Cloud API adapter implementing `MediaChannel`."""

    def __init__(
        self,
        *,
        phone_number_id: str,
        access_token: str,
        http_client: httpx.AsyncClient,
        graph_api_version: str = "v23.0",
        base_url: str = "https://graph.facebook.com",
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 15.0,
        timeout_seconds: float = 15.0,
        dry_run: bool = False,
        verify_media_dns: bool = True,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.phone_number_id = phone_number_id.strip()
        self.access_token = access_token.strip()
        self._http_client = http_client
        self.graph_api_version = graph_api_version.strip() or "v23.0"
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self.timeout_seconds = timeout_seconds
        self.dry_run = dry_run
        self.verify_media_dns = verify_media_dns
        self._sleep = sleep_fn
        self._rng = rng or random.Random()  # noqa: S311

    def _require_credentials(self) -> None:
        if self.dry_run:
            return
        if not self.access_token or not self.phone_number_id:
            raise MetaDeliveryError(
                "META_ACCESS_TOKEN and META_PHONE_NUMBER_ID must be configured; fail-closed.",
                retryable=False,
            )

    @property
    def messages_endpoint(self) -> str:
        return f"{self.base_url}/{self.graph_api_version}/{self.phone_number_id}/messages"

    @property
    def media_upload_endpoint(self) -> str:
        return f"{self.base_url}/{self.graph_api_version}/{self.phone_number_id}/media"

    @staticmethod
    def format_whatsapp_text(raw_text: str) -> str:
        """Convert markdown bold (`**x**`, `__x__`) to WhatsApp markup (`*x*`)."""
        if not raw_text:
            return ""
        text = re.sub(r"\*\*(.*?)\*\*", r"*\1*", raw_text)
        text = re.sub(r"__(.*?)__", r"*\1*", text)
        return text.strip()

    @staticmethod
    def is_within_24h_window(inbound_timestamp: datetime.datetime | str | None) -> bool:
        """Fail-closed 24-hour customer service window check (returns False on error/missing)."""
        if inbound_timestamp is None:
            return False
        try:
            if isinstance(inbound_timestamp, str):
                dt = datetime.datetime.fromisoformat(inbound_timestamp.replace("Z", "+00:00"))
            else:
                dt = inbound_timestamp
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=datetime.UTC)
            diff_seconds = (datetime.datetime.now(datetime.UTC) - dt).total_seconds()
            return 0.0 <= diff_seconds <= 86_400.0
        except (TypeError, ValueError):
            return False

    def _compute_backoff(self, attempt: int, retry_after_header: str | None = None) -> float:
        parsed_ra = parse_retry_after(retry_after_header)
        if parsed_ra is not None:
            return min(parsed_ra, self.max_backoff_seconds)
        cap = min(
            self.max_backoff_seconds,
            self.base_backoff_seconds * (2 ** (attempt - 1)),
        )
        return self._rng.uniform(0.0, cap)

    async def _post_json_with_retry(
        self,
        url: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self.access_token}",
            "Content-Type": "application/json",
        }
        last_error = "unknown"

        for attempt in range(1, self.max_retries + 1):
            try:
                response = await self._http_client.post(
                    url,
                    json=payload,
                    headers=headers,
                    timeout=self.timeout_seconds,
                )
                if response.status_code in {429, 500, 502, 503, 504}:
                    last_error = f"HTTP {response.status_code}"
                    if attempt >= self.max_retries:
                        raise MetaDeliveryError(
                            f"Meta Graph API {last_error} after {self.max_retries} attempts.",
                            status_code=response.status_code,
                            retryable=True,
                        )
                    delay = self._compute_backoff(attempt, response.headers.get("Retry-After"))
                    logger.warning(
                        "Meta Graph API %s (attempt %d/%d); retrying in %.2fs.",
                        last_error,
                        attempt,
                        self.max_retries,
                        delay,
                    )
                    await self._sleep(delay)
                    continue

                if response.status_code >= 400:
                    raise MetaDeliveryError(
                        f"Meta Graph API client error HTTP {response.status_code}.",
                        status_code=response.status_code,
                        retryable=False,
                    )

                body = response.json()
                return dict(body) if isinstance(body, dict) else {}

            except httpx.RequestError as exc:
                last_error = type(exc).__name__
                if attempt >= self.max_retries:
                    raise MetaDeliveryError(
                        f"Network error contacting Meta Graph API ({last_error}).",
                        retryable=True,
                    ) from exc
                delay = self._compute_backoff(attempt)
                logger.warning(
                    "Network error calling Meta Graph API (%s); retrying in %.2fs.",
                    last_error,
                    delay,
                )
                await self._sleep(delay)

        raise MetaDeliveryError(f"Meta Graph API request exhausted ({last_error}).", retryable=True)

    async def fetch_media(
        self,
        media_id: str,
        *,
        expected_mime: str | None = None,
    ) -> tuple[bytes, str]:
        """Real 2-step Meta Graph API media download with SSRF, redirect, MIME, and size guards."""
        self._require_credentials()
        safe_id = validate_safe_key(media_id, field_name="media_id")
        if self.dry_run:
            return b"", expected_mime or "audio/ogg"

        meta_url = f"{self.base_url}/{self.graph_api_version}/{safe_id}"
        headers = {"Authorization": f"Bearer {self.access_token}"}

        resp = await self._http_client.get(meta_url, headers=headers, timeout=self.timeout_seconds)
        if resp.status_code != 200:
            raise MetaDeliveryError(
                f"Failed to resolve Meta media metadata: HTTP {resp.status_code}.",
                status_code=resp.status_code,
                retryable=resp.status_code >= 500 or resp.status_code == 429,
            )

        info = resp.json()
        download_url = info.get("url")
        if not isinstance(download_url, str) or not download_url.strip():
            raise MetaDeliveryError("Meta media metadata response missing download 'url'.")

        declared_mime = info.get("mime_type")
        declared_size = info.get("file_size")
        size_int = int(declared_size) if declared_size is not None else None
        if isinstance(declared_mime, str) and declared_mime.strip():
            normalized_declared = validate_media_payload(
                content_type=declared_mime,
                content_length=size_int,
                max_size_bytes=MAX_MEDIA_SIZE_BYTES,
            )
            if expected_mime is not None:
                expected_base = expected_mime.split(";", 1)[0].strip().lower()
                if normalized_declared != expected_base:
                    raise MetaDeliveryError(
                        f"Meta media MIME mismatch: expected '{expected_base}', "
                        f"got '{normalized_declared}'."
                    )

        return await stream_media_with_cap(
            self._http_client,
            download_url,
            headers=headers,
            max_size_bytes=MAX_MEDIA_SIZE_BYTES,
            timeout_seconds=self.timeout_seconds,
            verify_dns=self.verify_media_dns,
        )

    async def upload_media(
        self,
        audio_bytes: bytes,
        *,
        mime_type: str = "audio/mpeg",
        filename: str = "reply.mp3",
    ) -> str:
        """Upload MP3 bytes directly to Meta Media API and return the resulting `media_id`."""
        self._require_credentials()
        if not audio_bytes:
            raise MetaDeliveryError("Cannot upload empty audio bytes to Meta Media API.")
        if self.dry_run:
            return f"dry_media_{uuid.uuid4().hex[:12]}"

        headers = {"Authorization": f"Bearer {self.access_token}"}
        files = {"file": (filename, audio_bytes, mime_type)}
        data = {"messaging_product": "whatsapp", "type": mime_type}

        response = await self._http_client.post(
            self.media_upload_endpoint,
            headers=headers,
            data=data,
            files=files,
            timeout=self.timeout_seconds,
        )
        if response.status_code >= 400:
            raise MetaDeliveryError(
                f"Meta Media API upload failed: HTTP {response.status_code}.",
                status_code=response.status_code,
                retryable=response.status_code >= 500 or response.status_code == 429,
            )

        body = response.json()
        media_id = body.get("id") if isinstance(body, dict) else None
        if not isinstance(media_id, str) or not media_id.strip():
            raise MetaDeliveryError("Meta Media API upload response missing 'id'.")
        return media_id

    async def send_text(
        self,
        target: DeliveryTarget,
        text: str,
        *,
        inbound_timestamp: datetime.datetime | None = None,
        template_name: str | None = None,
        template_params: list[dict[str, Any]] | None = None,
    ) -> str:
        """Send text within 24h window or approved template outside it (never logs target)."""
        self._require_credentials()
        if self.dry_run:
            return f"wamid.dry_{uuid.uuid4().hex[:12]}"

        recipient_fields = _recipient_payload(target)
        within_window = self.is_within_24h_window(inbound_timestamp)

        if within_window:
            payload: dict[str, Any] = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                **recipient_fields,
                "type": "text",
                "text": {"preview_url": False, "body": self.format_whatsapp_text(text)},
            }
        else:
            t_name = template_name or "price_result_ta"
            params = template_params or [{"type": "text", "text": text[:100]}]
            payload = {
                "messaging_product": "whatsapp",
                "recipient_type": "individual",
                **recipient_fields,
                "type": "template",
                "template": {
                    "name": t_name,
                    "language": {"code": "ta"},
                    "components": [{"type": "body", "parameters": params}],
                },
            }

        resp = await self._post_json_with_retry(self.messages_endpoint, payload)
        messages = resp.get("messages", [])
        return str(messages[0].get("id", "")) if messages else ""

    async def send_audio(self, target: DeliveryTarget, media_id: str) -> str:
        """Send outbound voice note using Meta Media API `media_id` (zero public SAS URLs)."""
        self._require_credentials()
        safe_id = validate_safe_key(media_id, field_name="media_id")
        if self.dry_run:
            return f"wamid.dry_audio_{uuid.uuid4().hex[:12]}"

        payload: dict[str, Any] = {
            "messaging_product": "whatsapp",
            "recipient_type": "individual",
            **_recipient_payload(target),
            "type": "audio",
            "audio": {"id": safe_id},
        }
        resp = await self._post_json_with_retry(self.messages_endpoint, payload)
        messages = resp.get("messages", [])
        return str(messages[0].get("id", "")) if messages else ""
