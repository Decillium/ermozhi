"""Azurite integration tests running the Slice 3 storage contracts against real emulator."""

from __future__ import annotations

import asyncio
import socket
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from src.contracts.v1 import (
    ClarificationSession,
    DraftExtraction,
    EncryptedDeliveryTarget,
    InboundInput,
    ProcessingStatus,
    SecurityRiskLevel,
    SecurityVerdict,
    WorkItemEnvelope,
)
from src.platform.azure_storage import (
    AsyncAzureBlobStore,
    AsyncAzureDedupStore,
    AsyncAzureSessionStore,
    AsyncAzureStatusStore,
    AsyncAzureWorkQueue,
    create_azure_storage_clients,
)
from src.platform.ports import ConcurrencyConflictError
from src.settings import AppSettings

AZURITE_CONN = (
    "DefaultEndpointsProtocol=http;AccountName=devstoreaccount1;"
    "AccountKey=Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/"
    "K1SZFPTOtr/KBHBeksoGMGw==;"
    "BlobEndpoint=http://127.0.0.1:10000/devstoreaccount1;"
    "QueueEndpoint=http://127.0.0.1:10001/devstoreaccount1;"
    "TableEndpoint=http://127.0.0.1:10002/devstoreaccount1;"
)


def _azurite_reachable() -> bool:
    for port in (10000, 10001, 10002):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                continue
        except OSError:
            return False
    return True


pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not _azurite_reachable(), reason="Azurite emulator not running locally"),
]


@pytest.mark.asyncio
async def test_azurite_end_to_end_storage_contracts() -> None:
    suffix = uuid.uuid4().hex[:8]
    settings = AppSettings(
        _env_file=None,
        app_env="test",
        storage_mode="azurite",
        azurite_connection_string=AZURITE_CONN,
    )
    clients = create_azure_storage_clients(settings)
    try:
        blob_store = AsyncAzureBlobStore(
            clients.blob_service,
            containers=(f"mkt-{suffix}", f"aud-{suffix}"),
        )
        await blob_store.ensure_containers()
        assert await blob_store.ping() is True

        etag1 = await blob_store.put_json(f"mkt-{suffix}", "snap/latest.json", {"ok": True})
        data, read_etag = await blob_store.get_json(f"mkt-{suffix}", "snap/latest.json")
        assert data == {"ok": True}
        assert read_etag == etag1
        with pytest.raises(ConcurrencyConflictError):
            await blob_store.put_json(
                f"mkt-{suffix}", "snap/latest.json", {"ok": False}, if_match='W/"stale"'
            )

        dedup = AsyncAzureDedupStore(clients.table_service, table_name=f"dedup{suffix}")
        await dedup.ensure_table()
        claims = await asyncio.gather(
            *[
                dedup.try_claim(
                    "meta_whatsapp",
                    f"wamid.{suffix}",
                    message_id=f"m{i}",
                    event_id=f"e{i}",
                    participant_ref="ab" + "0" * 30,
                    received_at=datetime.now(UTC).isoformat(),
                )
                for i in range(5)
            ]
        )
        assert sum(1 for ok, _ in claims if ok) == 1
        await dedup.mark_status("meta_whatsapp", f"wamid.{suffix}", ProcessingStatus.DELIVERED)

        sessions = AsyncAzureSessionStore(clients.table_service, table_name=f"sess{suffix}")
        await sessions.ensure_table()
        now = datetime.now(UTC)
        ref = "ef" + "2" * 30
        sess = ClarificationSession(
            session_id=f"s_{suffix}",
            participant_ref=ref,
            draft=DraftExtraction(offered_price=Decimal("14000"), unit="quintal"),
            missing_fields=("variety",),
            turn_count=1,
            created_at=now,
            updated_at=now,
            expires_at=now + timedelta(minutes=15),
        )
        s_etag = await sessions.upsert(sess)
        loaded, loaded_etag = await sessions.get_active(ref, now=now)
        assert loaded is not None and loaded.session_id == sess.session_id
        assert loaded_etag == s_etag
        with pytest.raises(ConcurrencyConflictError):
            await sessions.upsert(sess, etag="W/\"datetime'1999-01-01T00%3A00%3A00Z'\"")
        await sessions.delete(ref, sess.session_id)

        statuses = AsyncAzureStatusStore(clients.table_service, table_name=f"stat{suffix}")
        await statuses.ensure_table()
        await statuses.append_transition(
            f"wamid.{suffix}",
            ref,
            status="sent",
            occurred_at=now.isoformat(),
        )

        queue = AsyncAzureWorkQueue(
            clients.queue_service,
            inbound_queue=f"in-{suffix}",
            dlq_queue=f"dlq-{suffix}",
        )
        await queue.ensure_queues()
        assert await queue.ping() is True
        env = WorkItemEnvelope(
            message_id=f"msg_{suffix}",
            event_id=f"evt_{suffix}",
            provider_message_id=f"wamid.{suffix}",
            participant_ref=ref,
            conversation_ref=f"conv_{ref}",
            correlation_id=f"corr_{suffix}",
            received_at=now,
            input=InboundInput(kind="text", text="Virali 14500"),
            encrypted_target=EncryptedDeliveryTarget(
                key_id="k1",
                nonce_b64="AAAA",
                ciphertext_b64="BBBB",
            ),
            stage_1a_verdict=SecurityVerdict(level=SecurityRiskLevel.SAFE, stage="1A"),
        )
        await queue.enqueue(env)
        msgs = await queue.receive(max_messages=1, visibility_timeout=30)
        assert len(msgs) == 1
        dlq_id = await queue.dead_letter(msgs[0], reason="test", error_code="TEST")
        assert len(await queue.list_dead_letters()) == 1
        await queue.requeue_dead_letter(dlq_id, operator="ci", reason="verify")
        replayed = await queue.receive(max_messages=1, visibility_timeout=30)
        assert len(replayed) == 1
        await queue.delete(replayed[0])
    finally:
        await clients.close()
