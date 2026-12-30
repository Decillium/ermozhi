"""Async KEDA-scaled worker daemon (`python -m src.worker`)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import signal
import sys

import httpx

from src.channels.meta import MetaWhatsAppClient
from src.contracts.v1 import ProcessingStatus
from src.data.reader import MarketSnapshotReader
from src.decision_engine import DecisionEngine
from src.intelligence import GeminiIntelligenceAdapter
from src.language import LanguageEngine, TTSAdapter
from src.platform.azure_storage import (
    AsyncAzureBlobStore,
    AsyncAzureDedupStore,
    AsyncAzureSessionStore,
    AsyncAzureWorkQueue,
    create_azure_storage_clients,
)
from src.platform.ports import DedupStore, QueueMessage, WorkQueue
from src.platform.security import AesGcmTargetCipher
from src.platform.telemetry import TelemetryManager
from src.policy import load_policy
from src.settings import AppSettings, get_settings
from src.worker.pipeline import WorkerPipeline
from src.worker.session_manager import ClarificationSessionManager

logger = logging.getLogger(__name__)

MAX_DEQUEUE_COUNT = 5
VISIBILITY_TIMEOUT_SECONDS = 90
HEARTBEAT_INTERVAL_SECONDS = 30.0
MIN_IDLE_BACKOFF_SECONDS = 1.0
MAX_IDLE_BACKOFF_SECONDS = 5.0


async def _renew_heartbeat(
    work_queue: WorkQueue,
    msg: QueueMessage,
    *,
    visibility_timeout: int,
    interval_seconds: float,
) -> None:
    """Keep queue message invisible while long-running AI/TTS processing executes."""
    current = msg
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            new_receipt = await work_queue.renew_visibility(
                current,
                visibility_timeout=visibility_timeout,
            )
            current = type(
                "_LeaseRef",
                (),
                {
                    "message_id": current.message_id,
                    "pop_receipt": new_receipt,
                    "dequeue_count": current.dequeue_count,
                    "inserted_at": current.inserted_at,
                    "payload": current.payload,
                },
            )()
        except Exception as exc:
            logger.warning("Visibility renewal failed (%s).", type(exc).__name__)
            return


async def run_worker_loop(
    *,
    work_queue: WorkQueue,
    dedup_store: DedupStore,
    pipeline: WorkerPipeline,
    stop_event: asyncio.Event,
    max_dequeue_count: int = MAX_DEQUEUE_COUNT,
    visibility_timeout: int = VISIBILITY_TIMEOUT_SECONDS,
    heartbeat_interval: float = HEARTBEAT_INTERVAL_SECONDS,
    idle_backoff_min: float = MIN_IDLE_BACKOFF_SECONDS,
    idle_backoff_max: float = MAX_IDLE_BACKOFF_SECONDS,
) -> int:
    """Poll `work_queue`, renew visibility, route poison items to DLQ, drain gracefully."""
    processed = 0
    backoff = idle_backoff_min

    while not stop_event.is_set():
        messages = await work_queue.receive(
            max_messages=1,
            visibility_timeout=visibility_timeout,
        )
        if not messages:
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop_event.wait(), timeout=backoff)
            backoff = min(idle_backoff_max, backoff * 1.5)
            continue

        backoff = idle_backoff_min
        msg = messages[0]

        if msg.dequeue_count >= max_dequeue_count:
            logger.error(
                "Poison message detected (msg=%s, dequeue_count=%d); routing to DLQ.",
                msg.payload.message_id,
                msg.dequeue_count,
            )
            await work_queue.dead_letter(
                msg,
                reason=f"Exceeded max dequeue count ({max_dequeue_count})",
                error_code="POISON_MESSAGE",
            )
            await dedup_store.mark_status(
                msg.payload.provider,
                msg.payload.provider_message_id,
                ProcessingStatus.DEAD_LETTERED,
            )
            continue

        heartbeat = asyncio.create_task(
            _renew_heartbeat(
                work_queue,
                msg,
                visibility_timeout=visibility_timeout,
                interval_seconds=heartbeat_interval,
            )
        )
        try:
            await pipeline.process_envelope(msg.payload)
            await work_queue.delete(msg)
            processed += 1
        except Exception as exc:
            logger.exception(
                "Worker pipeline failed for msg=%s (attempt=%d).",
                msg.payload.message_id,
                msg.dequeue_count,
            )
            if msg.dequeue_count >= max_dequeue_count - 1:
                await work_queue.dead_letter(
                    msg,
                    reason=f"{type(exc).__name__}: {exc}",
                    error_code="PIPELINE_FAILURE",
                )
                await dedup_store.mark_status(
                    msg.payload.provider,
                    msg.payload.provider_message_id,
                    ProcessingStatus.DEAD_LETTERED,
                )
            else:
                await dedup_store.mark_status(
                    msg.payload.provider,
                    msg.payload.provider_message_id,
                    ProcessingStatus.FAILED,
                )
        finally:
            heartbeat.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await heartbeat

    return processed


async def _run_daemon(settings: AppSettings) -> int:
    policy = load_policy(settings.policy_path)
    clients = create_azure_storage_clients(settings)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()

    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    async with httpx.AsyncClient(timeout=15.0) as http_client:
        try:
            object_store = AsyncAzureBlobStore(
                clients.blob_service,
                containers=(settings.blob_container_market, settings.blob_container_audit),
            )
            work_queue = AsyncAzureWorkQueue(
                clients.queue_service,
                inbound_queue=settings.queue_inbound,
                dlq_queue=settings.queue_dlq,
            )
            dedup_store = AsyncAzureDedupStore(
                clients.table_service,
                table_name=settings.table_dedup,
                retention_days=settings.retention_days,
            )
            session_store = AsyncAzureSessionStore(
                clients.table_service,
                table_name=settings.table_sessions,
            )
            if settings.storage_mode == "azurite":
                await object_store.ensure_containers()
                await work_queue.ensure_queues()
                await dedup_store.ensure_table()
                await session_store.ensure_table()

            pipeline = WorkerPipeline(
                settings=settings,
                policy=policy,
                object_store=object_store,
                dedup_store=dedup_store,
                session_manager=ClarificationSessionManager(session_store, policy),
                snapshot_reader=MarketSnapshotReader(
                    object_store,
                    container=settings.blob_container_market,
                ),
                decision_engine=DecisionEngine(policy),
                extraction_provider=GeminiIntelligenceAdapter(
                    policy=policy,
                    api_key=settings.gemini_api_key,
                    model_name=settings.gemini_model,
                    timeout_seconds=settings.gemini_timeout_seconds,
                ),
                language_engine=LanguageEngine(policy, tts_adapter=TTSAdapter()),
                media_channel=MetaWhatsAppClient(
                    phone_number_id=settings.meta_phone_number_id,
                    access_token=settings.meta_access_token,
                    http_client=http_client,
                    graph_api_version=settings.meta_graph_api_version,
                    dry_run=settings.meta_dry_run,
                ),
                target_cipher=AesGcmTargetCipher(
                    keyring=settings.parse_encryption_keyring(),
                    active_key_id=settings.active_encryption_key_id,
                ),
            )

            logger.info("Ermozhi async worker started (env=%s).", settings.app_env)
            processed = await run_worker_loop(
                work_queue=work_queue,
                dedup_store=dedup_store,
                pipeline=pipeline,
                stop_event=stop_event,
            )
            logger.info("Ermozhi async worker drained cleanly (processed=%d).", processed)
            return 0
        finally:
            await clients.close()


def main() -> int:
    settings = get_settings()
    TelemetryManager.configure_logging(
        settings.log_level,
        json_logs=(settings.app_env == "production"),
    )
    try:
        return asyncio.run(_run_daemon(settings))
    except Exception:
        logger.exception("Worker daemon terminated with error.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
