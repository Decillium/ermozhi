"""Async operator CLI for inspecting and replaying `inbound-dlq` messages."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from typing import Any

from src.platform.azure_storage import AsyncAzureWorkQueue, create_azure_storage_clients
from src.platform.ports import WorkQueue
from src.platform.telemetry import TelemetryManager
from src.settings import AppSettings, get_settings

logger = logging.getLogger(__name__)


class EventReplayManager:
    """Replays dead-lettered messages preserving `correlation_id` and `conversation_ref`."""

    def __init__(self, work_queue: WorkQueue) -> None:
        self.work_queue = work_queue

    async def list_dead_letters(self, *, limit: int = 50) -> list[dict[str, Any]]:
        """List pending poison messages currently residing in `inbound-dlq`."""
        return await self.work_queue.list_dead_letters(limit=limit)

    async def replay_dead_letter(
        self,
        dlq_message_id: str,
        *,
        operator_id: str = "cli_operator",
        reason: str = "Manual operator replay",
    ) -> str:
        """Requeue a DLQ message back onto `inbound-work` and return its new queue ID."""
        new_id = await self.work_queue.requeue_dead_letter(
            dlq_message_id,
            operator=operator_id,
            reason=reason,
        )
        logger.info(
            "Replayed DLQ item %s -> inbound-work id=%s (operator=%s, reason=%s).",
            dlq_message_id,
            new_id,
            operator_id,
            reason,
        )
        return new_id


async def _run_cli(args: argparse.Namespace, settings: AppSettings) -> int:
    clients = create_azure_storage_clients(settings)
    try:
        queue = AsyncAzureWorkQueue(
            clients.queue_service,
            inbound_queue=settings.queue_inbound,
            dlq_queue=settings.queue_dlq,
        )
        manager = EventReplayManager(queue)
        if args.list_dlq:
            items = await manager.list_dead_letters()
            logger.info("Dead-letter queue contains %d item(s).", len(items))
            for item in items:
                logger.info(
                    "DLQ id=%s msg=%s code=%s reason=%s",
                    item.get("dlq_message_id"),
                    item.get("original_message_id"),
                    item.get("error_code"),
                    item.get("reason"),
                )
            return 0
        if args.replay_dlq:
            await manager.replay_dead_letter(
                args.replay_dlq,
                operator_id=args.operator,
                reason=args.reason,
            )
            return 0
        logger.error("No action provided. Use --list-dlq or --replay-dlq <id>.")
        return 2
    finally:
        await clients.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Ermozhi v2 DLQ Replay CLI")
    parser.add_argument("--list-dlq", action="store_true", help="List dead-lettered messages")
    parser.add_argument("--replay-dlq", type=str, help="DLQ message ID or dlq_id to replay")
    parser.add_argument("--operator", type=str, default="cli_operator", help="Operator identity")
    parser.add_argument("--reason", type=str, default="Manual replay", help="Audit reason")
    args = parser.parse_args()

    settings = get_settings()
    TelemetryManager.configure_logging(
        settings.log_level,
        json_logs=(settings.app_env == "production"),
    )
    try:
        return asyncio.run(_run_cli(args, settings))
    except Exception:
        logger.exception("Replay CLI failed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
