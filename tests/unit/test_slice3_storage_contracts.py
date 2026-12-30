"""Contract tests for Slice 3 storage ports, auth guards, path validation, and fakes."""

from __future__ import annotations

import asyncio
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
    MAX_QUEUE_RAW_JSON_BYTES,
    BlobPathBuilder,
    UnsafeStoragePathError,
    create_azure_storage_clients,
    validate_blob_path,
    validate_container_name,
    validate_table_key,
)
from src.platform.memory_storage import (
    InMemoryDedupStore,
    InMemoryObjectStore,
    InMemorySessionStore,
    InMemoryStatusStore,
    InMemoryWorkQueue,
)
from src.platform.ports import (
    ConcurrencyConflictError,
    DedupStore,
    ObjectStore,
    QueuePayloadTooLargeError,
    SessionStore,
    StatusStore,
    StorageAuthError,
    WorkQueue,
)
from src.settings import AppSettings


def _sample_envelope(
    message_id: str = "msg_001",
    *,
    text: str = "Virali 14500",
) -> WorkItemEnvelope:
    return WorkItemEnvelope(
        message_id=message_id,
        event_id=f"evt_{message_id}",
        provider_message_id=f"wamid.{message_id}",
        participant_ref="ab" + "0" * 30,
        conversation_ref="conv_" + "ab" + "0" * 30,
        correlation_id=f"corr_{message_id}",
        received_at=datetime.now(UTC),
        input=InboundInput(kind="text", text=text),
        encrypted_target=EncryptedDeliveryTarget(
            key_id="k1",
            nonce_b64="AAAA",
            ciphertext_b64="BBBB",
        ),
        stage_1a_verdict=SecurityVerdict(level=SecurityRiskLevel.SAFE, stage="1A"),
    )


def test_fakes_satisfy_runtime_checkable_protocols() -> None:
    assert isinstance(InMemoryObjectStore(), ObjectStore)
    assert isinstance(InMemoryWorkQueue(), WorkQueue)
    assert isinstance(InMemoryDedupStore(), DedupStore)
    assert isinstance(InMemorySessionStore(), SessionStore)
    assert isinstance(InMemoryStatusStore(), StatusStore)


def test_auth_factory_rejects_azurite_in_production_and_memory_mode() -> None:
    prod_azurite = AppSettings.model_construct(
        app_env="production",
        storage_mode="azurite",
        azurite_connection_string="DefaultEndpointsProtocol=http;AccountName=devstoreaccount1;",
    )
    with pytest.raises(StorageAuthError, match="strictly prohibited"):
        create_azure_storage_clients(prod_azurite)

    memory_cfg = AppSettings(_env_file=None, app_env="test", storage_mode="memory")
    with pytest.raises(StorageAuthError, match="STORAGE_MODE='memory'"):
        create_azure_storage_clients(memory_cfg)

    azure_missing_account = AppSettings.model_construct(
        app_env="development",
        storage_mode="azure",
        storage_account_name="",
    )
    with pytest.raises(StorageAuthError, match="STORAGE_ACCOUNT_NAME"):
        create_azure_storage_clients(azure_missing_account)


@pytest.mark.parametrize(
    "bad_path",
    ["", "/leading", "../escape.json", "a/../b.json", "a\\b.json", "a//b.json", "a\x00b.json"],
)
def test_validate_blob_path_rejects_unsafe_paths(bad_path: str) -> None:
    with pytest.raises(UnsafeStoragePathError):
        validate_blob_path(bad_path)


@pytest.mark.parametrize("bad_key", ["", "a/b", "a\\b", "a#b", "a?b", "a..b", " padded", "a\nb"])
def test_validate_table_key_rejects_forbidden_chars(bad_key: str) -> None:
    with pytest.raises(UnsafeStoragePathError):
        validate_table_key(bad_key)


def test_blob_path_builder_and_container_names() -> None:
    assert validate_container_name("market") == "market"
    with pytest.raises(UnsafeStoragePathError):
        validate_container_name("bad--name")

    assert (
        BlobPathBuilder.market_snapshot_latest_path("Turmeric", "Finger", "Erode")
        == "snapshots/turmeric/finger/erode/latest.json"
    )
    assert (
        BlobPathBuilder.audit_event_path("2026-12-24T01:00:00Z", "msg_123")
        == "events/2026/12/24/msg_123.json"
    )


async def test_object_store_etag_conditional_write_and_readonly_ping() -> None:
    store = InMemoryObjectStore()
    assert await store.ping() is True
    assert await store.list_prefix("market", "") == []

    etag1 = await store.put_json("market", "snapshots/latest.json", {"v": 1})
    payload, read_etag = await store.get_json("market", "snapshots/latest.json")
    assert payload == {"v": 1}
    assert read_etag == etag1

    etag2 = await store.put_json("market", "snapshots/latest.json", {"v": 2}, if_match=etag1)
    assert etag2 != etag1

    with pytest.raises(ConcurrencyConflictError):
        await store.put_json("market", "snapshots/latest.json", {"v": 3}, if_match=etag1)

    await store.put_bytes(
        "audit", "bin/test.bin", b"hello", content_type="application/octet-stream"
    )
    assert await store.exists("audit", "bin/test.bin") is True
    assert await store.get_bytes("audit", "bin/test.bin") == b"hello"
    assert await store.delete("audit", "bin/test.bin") is True
    assert await store.delete("audit", "bin/test.bin") is False


async def test_dedup_store_concurrent_try_claim_single_winner() -> None:
    store = InMemoryDedupStore()

    async def _claim(idx: int) -> tuple[bool, dict[str, object] | None]:
        return await store.try_claim(
            "meta_whatsapp",
            "wamid.race.1",
            message_id=f"msg_{idx}",
            event_id=f"evt_{idx}",
            participant_ref="p" * 32,
            received_at="2026-12-24T00:00:00Z",
        )

    results = await asyncio.gather(*[_claim(i) for i in range(10)])
    winners = [r for r in results if r[0] is True]
    losers = [r for r in results if r[0] is False]
    assert len(winners) == 1
    assert len(losers) == 9
    assert all(r[1] is not None for r in losers)

    await store.mark_status("meta_whatsapp", "wamid.race.1", ProcessingStatus.DELIVERED)
    _, existing = await store.try_claim(
        "meta_whatsapp",
        "wamid.race.1",
        message_id="msg_late",
        event_id="evt_late",
        participant_ref="p" * 32,
        received_at="2026-12-24T00:00:01Z",
    )
    assert existing is not None
    assert existing["status"] == ProcessingStatus.DELIVERED.value


async def test_session_store_etag_conflict_ttl_and_purge() -> None:
    store = InMemorySessionStore()
    now = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)
    ref = "cd" + "1" * 30
    session = ClarificationSession(
        session_id="sess_1",
        participant_ref=ref,
        draft=DraftExtraction(offered_price=Decimal("14000"), unit="quintal"),
        missing_fields=("variety",),
        turn_count=1,
        created_at=now,
        updated_at=now,
        expires_at=now + timedelta(minutes=15),
    )

    etag1 = await store.upsert(session)
    loaded, read_etag = await store.get_active(ref, now=now + timedelta(minutes=5))
    assert loaded == session
    assert read_etag == etag1

    # Conditional update succeeds with fresh ETag
    updated = session.model_copy(update={"turn_count": 2})
    etag2 = await store.upsert(updated, etag=etag1)
    assert etag2 != etag1

    # Stale ETag raises ConcurrencyConflictError (HTTP 412)
    with pytest.raises(ConcurrencyConflictError):
        await store.upsert(updated, etag=etag1)

    # Expired session is invisible to get_active and purged cleanly
    expired_read, expired_etag = await store.get_active(ref, now=now + timedelta(minutes=15))
    assert expired_read is None
    assert expired_etag is None
    assert await store.purge_expired(now=now + timedelta(minutes=16)) == 1


async def test_work_queue_visibility_timeout_dlq_requeue_and_size_cap() -> None:
    fake_now = [100.0]
    queue = InMemoryWorkQueue(clock=lambda: fake_now[0])

    oversize = _sample_envelope("big", text="x" * (MAX_QUEUE_RAW_JSON_BYTES + 100))
    with pytest.raises(QueuePayloadTooLargeError):
        await queue.enqueue(oversize)

    await queue.enqueue(_sample_envelope("m1"))
    batch1 = await queue.receive(max_messages=1, visibility_timeout=60)
    assert len(batch1) == 1
    assert batch1[0].dequeue_count == 1

    # Invisible during timeout window
    assert await queue.receive(max_messages=1, visibility_timeout=60) == []

    # Renew extends lease further
    new_pop = await queue.renew_visibility(batch1[0], visibility_timeout=120)
    assert new_pop != batch1[0].pop_receipt
    fake_now[0] += 70.0
    assert await queue.receive(max_messages=1, visibility_timeout=60) == []

    # Expires after renewal -> redelivered with dequeue_count=2
    fake_now[0] += 60.0
    batch2 = await queue.receive(max_messages=1, visibility_timeout=60)
    assert len(batch2) == 1
    assert batch2[0].dequeue_count == 2

    # Dead-letter moves message to DLQ and removes from inbound
    dlq_id = await queue.dead_letter(batch2[0], reason="poison", error_code="BOOM")
    dlq_items = await queue.list_dead_letters()
    assert len(dlq_items) == 1
    assert dlq_items[0]["error_code"] == "BOOM"

    # Requeue puts message back onto inbound with attempt=1 and replay metadata
    await queue.requeue_dead_letter(dlq_id, operator="ops_admin", reason="bug fixed")
    assert await queue.list_dead_letters() == []

    replayed = await queue.receive(max_messages=1, visibility_timeout=60)
    assert len(replayed) == 1
    assert replayed[0].payload.replay_metadata is not None
    assert replayed[0].payload.replay_metadata.replayed_by == "ops_admin"
    await queue.delete(replayed[0])

    # Purge expired dead letters
    msg = _sample_envelope("m2")
    await queue.enqueue(msg)
    b3 = await queue.receive(max_messages=1, visibility_timeout=30)
    await queue.dead_letter(b3[0], reason="old", error_code="OLD")
    assert (
        await queue.purge_expired_dead_letters(cutoff=datetime.now(UTC) + timedelta(minutes=1)) == 1
    )


async def test_status_store_concurrent_append_no_lost_updates() -> None:
    store = InMemoryStatusStore()
    base = datetime(2026, 12, 24, 6, 0, tzinfo=UTC)

    await asyncio.gather(
        *[
            store.append_transition(
                "wamid.1",
                "p" * 32,
                status="sent" if i % 2 == 0 else "delivered",
                occurred_at=(base + timedelta(milliseconds=i)).isoformat(),
            )
            for i in range(10)
        ]
    )
    assert len(store.all_rows()) == 10
    assert await store.purge_older_than(cutoff=base + timedelta(days=1)) == 10
