"""Unit tests for MetaWhatsAppClient v2 (BSUID/E.164 exclusivity, Media API, retries)."""

from __future__ import annotations

import datetime
import email.utils
import json
import random

import httpx
import pytest
import respx

from src.channels.meta import MetaDeliveryError, MetaWhatsAppClient
from src.contracts.v1 import DeliveryTarget
from src.platform.ports import MediaChannel
from src.platform.security import MediaValidationError, SSRFProtectionError


@respx.mock
async def test_bsuid_and_e164_mutual_exclusivity_and_media_upload_send() -> None:
    sent_bodies: list[dict[str, object]] = []

    def _msg_handler(request: httpx.Request) -> httpx.Response:
        sent_bodies.append(json.loads(request.content.decode("utf-8")))
        return httpx.Response(200, json={"messages": [{"id": "wamid.out.1"}]})

    respx.post("https://graph.facebook.com/v23.0/123456/messages").mock(side_effect=_msg_handler)
    respx.post("https://graph.facebook.com/v23.0/123456/media").mock(
        return_value=httpx.Response(200, json={"id": "meta_audio_999"})
    )

    async with httpx.AsyncClient() as http_client:
        client = MetaWhatsAppClient(
            phone_number_id="123456",
            access_token="EAA_token",
            http_client=http_client,
            verify_media_dns=False,
        )
        assert isinstance(client, MediaChannel)

        now = datetime.datetime.now(datetime.UTC)
        bsuid_target = DeliveryTarget(kind="bsuid", value="IN.40731866125599102847")
        phone_target = DeliveryTarget(kind="phone", value="919876543210")

        await client.send_text(bsuid_target, "**Hello**", inbound_timestamp=now)
        await client.send_text(phone_target, "Hi", inbound_timestamp=now)

        media_id = await client.upload_media(b"mp3_bytes", mime_type="audio/mpeg")
        assert media_id == "meta_audio_999"
        await client.send_audio(bsuid_target, media_id)

    # BSUID text: `recipient` set, `to` absent
    assert sent_bodies[0]["recipient"] == "IN.40731866125599102847"
    assert "to" not in sent_bodies[0]

    # E.164 text: `to` set, `recipient` absent
    assert sent_bodies[1]["to"] == "919876543210"
    assert "recipient" not in sent_bodies[1]

    # Outbound audio sends Meta Media ID (zero SAS URLs)
    assert sent_bodies[2]["recipient"] == "IN.40731866125599102847"
    assert "to" not in sent_bodies[2]
    assert sent_bodies[2]["audio"] == {"id": "meta_audio_999"}


@respx.mock
async def test_fetch_media_two_step_ssrf_and_stream_guards() -> None:
    respx.get("https://graph.facebook.com/v23.0/media_ok").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "https://lookaside.fbsbx.com/whatsapp/audio.ogg",
                "mime_type": "audio/ogg; codecs=opus",
                "file_size": 12,
            },
        )
    )
    respx.get("https://lookaside.fbsbx.com/whatsapp/audio.ogg").mock(
        return_value=httpx.Response(
            200,
            headers={"Content-Type": "audio/ogg; codecs=opus"},
            content=b"OggS_payload",
        )
    )

    respx.get("https://graph.facebook.com/v23.0/media_ssrf").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "https://169.254.169.254/latest/meta-data",
                "mime_type": "audio/ogg",
                "file_size": 12,
            },
        )
    )

    respx.get("https://graph.facebook.com/v23.0/media_bad_mime").mock(
        return_value=httpx.Response(
            200,
            json={
                "url": "https://lookaside.fbsbx.com/whatsapp/evil.html",
                "mime_type": "text/html",
                "file_size": 100,
            },
        )
    )

    async with httpx.AsyncClient() as http_client:
        client = MetaWhatsAppClient(
            phone_number_id="123456",
            access_token="EAA_token",
            http_client=http_client,
            verify_media_dns=False,
        )
        data, mime = await client.fetch_media("media_ok", expected_mime="audio/ogg")
        assert data == b"OggS_payload"
        assert mime == "audio/ogg"

        with pytest.raises(SSRFProtectionError):
            await client.fetch_media("media_ssrf")

        with pytest.raises(MediaValidationError):
            await client.fetch_media("media_bad_mime")


@respx.mock
async def test_meta_client_fail_closed_creds_jitter_retry_and_24h_window() -> None:
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    http_date = email.utils.format_datetime(
        datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=3),
        usegmt=True,
    )
    route = respx.post("https://graph.facebook.com/v23.0/123456/messages").mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": http_date}),
            httpx.Response(200, json={"messages": [{"id": "wamid.ok"}]}),
        ]
    )

    async with httpx.AsyncClient() as http_client:
        missing = MetaWhatsAppClient(
            phone_number_id="",
            access_token="",
            http_client=http_client,
        )
        with pytest.raises(MetaDeliveryError, match="must be configured"):
            await missing.send_text(DeliveryTarget(kind="phone", value="919876543210"), "hi")

        client = MetaWhatsAppClient(
            phone_number_id="123456",
            access_token="EAA_token",
            http_client=http_client,
            sleep_fn=_fake_sleep,
            rng=random.Random(7),  # noqa: S311
        )
        wamid = await client.send_text(
            DeliveryTarget(kind="phone", value="919876543210"),
            "hello",
            inbound_timestamp=datetime.datetime.now(datetime.UTC),
        )
        assert wamid == "wamid.ok"
        assert route.call_count == 2
        assert len(sleeps) == 1 and 0.0 <= sleeps[0] <= 4.0

    # Fail-closed 24h window check
    assert MetaWhatsAppClient.is_within_24h_window(None) is False
    assert MetaWhatsAppClient.is_within_24h_window("not-a-timestamp") is False
    assert (
        MetaWhatsAppClient.is_within_24h_window(
            datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=25)
        )
        is False
    )
    assert (
        MetaWhatsAppClient.is_within_24h_window(
            datetime.datetime.now(datetime.UTC) - datetime.timedelta(hours=1)
        )
        is True
    )
