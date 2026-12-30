# Changelog

All notable changes to **Ermozhi** are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [2.0.0] - 2026-12-24

### Added
- **Single-Storage-Account Azure Architecture:** Async Managed-Identity adapters (`src/platform/azure_storage/`) for Azure Blob (`market`, `audit`), Queue (`inbound-work`, `inbound-dlq`), and Table (`InboundDedup`, `ClarificationSessions`, `DeliveryStatuses`), plus honest in-memory fakes and `docker-compose.yml` Azurite integration suite.
- **Externalized Policy & Taxonomy:** Versioned YAML policy (`config/policies/turmeric_erode_v1.yaml`), Pydantic v2 validation (`src/contracts/v1/policy.py`), and word-boundary Unicode variety/unit taxonomy (`src/policy/taxonomy.py`) with exact `Decimal` conversions.
- **Privacy & Meta 2026 BSUID Support:** Keyed HMAC-SHA256 `participant_ref` hashing, AES-256-GCM envelope encryption with AAD binding and multi-key rotation (`src/platform/security/crypto.py`), and mutually exclusive BSUID (`recipient`) / E.164 (`to`) Meta Cloud API delivery.
- **Two-Stage Security Evaluation Layer:** Stage 1A deterministic risk gate (`SAFE` | `MODERATE` | `HIGH_RISK`, silent spam drop, zero-LLM refusal short-circuit) and Stage 1B random-nonce delimiter isolation with mandatory structured `security_classification`.
- **15-Minute Multi-Turn Clarification State Machine:** ETag optimistic-concurrency session manager (`src/worker/session_manager.py`) supporting partial-draft merging, TTL expiry reset, new-quote override, max-turns reset, and security-interrupt preservation.
- **Real Voice Pipeline (Inbound & Outbound):** Two-step Meta Graph API media fetch with SSRF/MIME/size checks and outbound in-memory Edge TTS upload via Meta Media API (`POST /{phone_number_id}/media`).
- **Async Worker Daemon & Operations Tools:** `python -m src.worker` with visibility-timeout renewal heartbeat, poison-message routing (`dequeue_count >= 5`) to `inbound-dlq`, graceful `SIGTERM` drain, async `src.worker.jobs.cleanup`, and `src.tools.replay` CLI.
- **Hardened Gateway Factory:** `src.app:create_app()` with lifespan DI, correlation ID propagation, `1 MB` body size guard (`413`), batched `messages[]` processing, read-only `/api/v1/health/ready`, and fail-closed signed `/api/v1/channels/meta-whatsapp/status`.
- **Packaging, IaC, CI/CD & Docs:** `pyproject.toml`, `.env.example`, hardened non-root multi-stage `Dockerfile`, updated Bicep/ACA/KEDA manifests with near-\$0 cost guardrails, `.github/workflows/ci.yml`, deploy-parity tests, `CONTRIBUTING.md`, `SECURITY.md`, and `CODE_OF_CONDUCT.md`.

### Changed
- `DecisionEngine` is now pure zero-I/O Python driven exclusively by injected `PolicyConfig` and exact `Decimal` math.
- `DataGovInAdapter` migrated from sync `requests` to async `httpx.AsyncClient` with full-jitter backoff and numeric/HTTP-date `Retry-After`.
- `IngestionRunner` merges into a rolling 14-day curated window across month boundaries and preserves last-good `latest.json` on upstream outages.
- `TelemetryManager` attaches `ContextCorrelationFilter` and `PIIMaskingFilter` onto root logging handlers with structured JSON output in production.
- `RateLimiter` upgraded to bounded `OrderedDict` LRU + sliding window keyed by `participant_ref`.
- `.github/workflows/publish-image.yml` gated on CI and switched to commit SHA / semver GHCR tags.

### Removed
- Removed `ConfidenceStr` hack, legacy compatibility fields in `DecisionOutput`, `evaluate_legacy`, `AgmarknetAdapter` stub, `b"dummy_audio_bytes"`, and `GET /audio/{filename}`.
- Deleted legacy `src/data/storage/`, `src/platform/storage/`, `src/gateway/security/`, `src/worker/lease_manager.py`, `src/worker/jobs/reconciliation.py`, `src/contracts/domain.py`, `deploy/azure/jobs/reconciliation-job.yaml`, `requirements.txt`, `pytest.ini`, and obsolete pre-v2 tests.
