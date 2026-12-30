"""Pure FastAPI application factory for Ermozhi v2 API Gateway.

Zero import-time side effects: logging, policy loading, storage clients, and crypto
are initialized strictly inside `create_app()` / FastAPI lifespan.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Response, status

from src.gateway.deps import AppDependencies
from src.gateway.middleware.correlation import CorrelationAndBodyLimitMiddleware
from src.gateway.middleware.rate_limit import RateLimiter
from src.gateway.routes import health_router, meta_router, status_router
from src.platform.azure_storage import (
    AsyncAzureBlobStore,
    AsyncAzureDedupStore,
    AsyncAzureStatusStore,
    AsyncAzureWorkQueue,
    create_azure_storage_clients,
)
from src.platform.security import AesGcmTargetCipher, DeterministicSecurityGate
from src.platform.telemetry import TelemetryManager
from src.policy import load_policy
from src.settings import AppSettings, get_settings

logger = logging.getLogger(__name__)


def _build_runtime_dependencies(
    settings: AppSettings,
) -> tuple[
    AppDependencies,
    Any,
    AsyncAzureBlobStore,
    AsyncAzureWorkQueue,
    AsyncAzureDedupStore,
    AsyncAzureStatusStore,
]:
    """Build real async Azure/Azurite dependencies for lifespan management."""
    policy = load_policy(settings.policy_path)
    clients = create_azure_storage_clients(settings)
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
    status_store = AsyncAzureStatusStore(
        clients.table_service,
        table_name=settings.table_statuses,
        retention_days=settings.retention_days,
    )
    target_cipher = AesGcmTargetCipher(
        keyring=settings.parse_encryption_keyring(),
        active_key_id=settings.active_encryption_key_id,
    )
    security_gate = DeterministicSecurityGate(
        max_text_chars=policy.security.max_text_chars,
        soft_text_chars=policy.security.soft_text_chars,
        max_audio_bytes=policy.security.max_audio_bytes,
        max_audio_duration_seconds=float(policy.security.max_audio_duration_seconds),
    )
    deps = AppDependencies(
        settings=settings,
        policy=policy,
        object_store=object_store,
        work_queue=work_queue,
        dedup_store=dedup_store,
        status_store=status_store,
        target_cipher=target_cipher,
        security_gate=security_gate,
        rate_limiter=RateLimiter(max_requests=30, window_seconds=60),
        hmac_key=settings.participant_hmac_key_bytes(),
    )
    return deps, clients, object_store, work_queue, dedup_store, status_store


def create_app(
    settings: AppSettings | None = None,
    *,
    deps_override: AppDependencies | None = None,
) -> FastAPI:
    """Create and configure the Ermozhi v2 FastAPI gateway application."""
    resolved_settings = (
        deps_override.settings if deps_override is not None else (settings or get_settings())
    )

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        TelemetryManager.configure_logging(
            resolved_settings.log_level,
            json_logs=(resolved_settings.app_env == "production"),
        )
        clients: Any | None = None
        if deps_override is not None:
            application.state.deps = deps_override
        else:
            deps, clients, blob_s, queue_s, dedup_s, status_s = _build_runtime_dependencies(
                resolved_settings
            )
            application.state.deps = deps
            if resolved_settings.storage_mode == "azurite":
                await blob_s.ensure_containers()
                await queue_s.ensure_queues()
                await dedup_s.ensure_table()
                await status_s.ensure_table()
        logger.info("Ermozhi API Gateway started (env=%s).", resolved_settings.app_env)
        try:
            yield
        finally:
            if clients is not None:
                await clients.close()
            logger.info("Ermozhi API Gateway shut down cleanly.")

    application = FastAPI(
        title="Ermozhi API Gateway",
        description="Privacy-first Meta WhatsApp Cloud API gateway (v2)",
        version="2.0.0",
        lifespan=lifespan,
    )
    application.add_middleware(CorrelationAndBodyLimitMiddleware)

    application.include_router(health_router)
    application.include_router(meta_router)
    application.include_router(status_router)

    @application.get("/")
    @application.get("/health")
    async def service_metadata() -> dict[str, Any]:
        return {
            "status": "healthy",
            "service": "Ermozhi API Gateway",
            "version": "2.0.0",
            "channel": "Meta WhatsApp Cloud API",
            "environment": resolved_settings.app_env,
        }

    @application.get("/favicon.ico")
    async def favicon() -> Response:
        return Response(status_code=status.HTTP_204_NO_CONTENT)

    return application
