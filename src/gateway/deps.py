"""Lifespan-scoped dependency injection container and FastAPI `Depends()` providers."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Request

from src.contracts.v1 import PolicyConfig
from src.gateway.middleware.rate_limit import RateLimiter
from src.platform.ports import (
    DedupStore,
    ObjectStore,
    SecurityEvaluator,
    StatusStore,
    TargetCipher,
    WorkQueue,
)
from src.settings import AppSettings


@dataclass
class AppDependencies:
    """Shared per-process dependency bundle wired once inside FastAPI lifespan."""

    settings: AppSettings
    policy: PolicyConfig
    object_store: ObjectStore
    work_queue: WorkQueue
    dedup_store: DedupStore
    status_store: StatusStore
    target_cipher: TargetCipher
    security_gate: SecurityEvaluator
    rate_limiter: RateLimiter
    hmac_key: bytes


def get_deps(request: Request) -> AppDependencies:
    """Retrieve lifespan-scoped `AppDependencies` from `app.state`."""
    deps: AppDependencies = request.app.state.deps
    return deps


def get_settings_dep(request: Request) -> AppSettings:
    return get_deps(request).settings


def get_object_store(request: Request) -> ObjectStore:
    return get_deps(request).object_store


def get_work_queue(request: Request) -> WorkQueue:
    return get_deps(request).work_queue


def get_dedup_store(request: Request) -> DedupStore:
    return get_deps(request).dedup_store


def get_status_store(request: Request) -> StatusStore:
    return get_deps(request).status_store


def get_target_cipher(request: Request) -> TargetCipher:
    return get_deps(request).target_cipher


def get_security_gate(request: Request) -> SecurityEvaluator:
    return get_deps(request).security_gate


def get_rate_limiter(request: Request) -> RateLimiter:
    return get_deps(request).rate_limiter
