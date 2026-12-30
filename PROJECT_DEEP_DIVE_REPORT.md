# Ermozhi — Deep-Dive Technical Architecture & Engineering Audit Report

> **Audit Mode:** Strictly read-only repository inspection (no application code modified, refactored, or added).  
> **Repository Root:** `f:\Program Files\vs code\Decillium_farmerProduct`  
> **Audit Date:** 2026-12-23  
> **Scope:** All non-ignored files recursively across `src/` (56 Python modules, 5,158 lines), `tests/` (24 Python files, 2,662 lines + 3 JSON fixtures), `deploy/`, `.github/`, root configs, and documentation.  
> **Verification Boundary:** Static source-level audit of every executable file. Pytest could not be executed in this sandbox because only the Windows Store `python.exe` alias is on PATH (and no `.venv/` exists in the workspace). Test counts below are verified statically from source (`18` test files, `118` unparametrized `test_*` functions, `4` `@pytest.mark.parametrize` decorators); `PRODUCTION_RCA_REPORT.md` records a prior run of `158 passed, 1 warning`. Live Azure runtime, Key Vault secrets, Meta dashboard delivery logs, and `data.gov.in` / Gemini API connectivity were not probed.

---

## 1. Executive & Domain Summary

### 1.1 Problem & Product Domain

**Ermozhi** (also referenced in older docs/walkthroughs as **Ulavan Connect** and built by **AI Fortune — Team-382** for GDG Coimbatore *Tech for Good 2026*) is a **WhatsApp-based, Tamil-first AI market price verification assistant** for smallholder turmeric farmers in **Erode district, Tamil Nadu, India**.

- **Target users:** Small and marginal turmeric farmers (< 2 ha) selling **Finger (`Virali` / விரலி)** and **Bulb (`Kizhangu` / கிழங்கு)** turmeric directly at the farm gate, typically in 10–30 quintal lots.
- **Core problem addressed:** Information asymmetry and variety/grade mispricing during rapid farm-gate negotiations. Farmers accept trader quotes without verifying official mandi modal prices.
- **Intended workflow:** Farmer sends a Tamil (or English/Tanglish) voice note or text on WhatsApp quoting a trader's offer → Gateway verifies Meta webhook signature and durably persists an event/inbox item → Worker extracts `{crop, variety, offered_price, unit, quantity, location}` via Gemini → Decision Engine evaluates the offer against a quality-gated AGMARKNET/`data.gov.in` market snapshot → Language/TTS layer renders a Tamil (or English) recommendation + optional voice note → Outbound Meta Cloud API delivers the reply within the 24-hour WhatsApp service window.

> **Documentation vs. Code Drift Alert:** `PROPOSAL.md` and `docs/README.md` describe thresholds of **≥ 78% Fair Price / 70–78% Negotiate / < 70% Too Low**, while the actual `DecisionEngine` (`src/decision_engine/engine.py`) enforces **≥ 90% `SELL` / 80–90% `NEGOTIATE` / < 80% `HOLD`** (plus `WAIT` on evidence-gate failure). `PROPOSAL.md` and `docs/README.md` also mention e-NAM CSVs and Azure Speech / gTTS; the code instead targets `data.gov.in` JSON API and `edge-tts`.

### 1.2 Current Maturity Stage

The codebase is a **well-structured post-hackathon prototype / modular monolith in mid-migration** toward an event-driven Azure Container Apps architecture. Unit-level domain logic is clean and well-factored, **but end-to-end production execution is currently broken by multiple independent integration defects**.

| Feature / Subsystem | Status | Evidence & Notes |
|---|---|---|
| Canonical Pydantic v1 contracts | **Working / Complete** | `src/contracts/v1/*.py` defines immutable-intent event, intelligence, market, decision, and language schemas (with minor legacy hacks like `ConfidenceStr`). |
| Deterministic Decision Engine | **Working (with gaps)** | `src/decision_engine/engine.py` is pure, zero-IO, deterministic with evidence gates, scoring, confidence caps, and risk assessment. Gaps: no unit conversion (e.g., kg→quintal), `OFFER_MATERIALLY_LOW` unused, `facts` missing `crop`/`variety`/`district`. |
| Market record normalizer & snapshot builder | **Working (with bugs)** | `src/data/ingestion/normalizer.py` & `src/data/snapshots/publisher.py` handle Tamil/English synonyms, date parsing, dedup fingerprints, median/volatility/trend, and freshness SLAs. Bugs: substring synonym collision, batch-only snapshot windowing. |
| FastAPI gateway (`GET`/`POST` Meta webhook, health, static `/audio`) | **Partially Implemented** | Routes exist and work under mocked unit tests, but suffer from critical secret fallbacks (`"test_meta_app_secret"`, `"default_verify_token"`), leftover debug PII logs, missing `status.py` auth/path validation, and non-atomic `EventStore` writes. |
| Delivery status callback (`POST /api/v1/channels/meta-whatsapp/status`) | **Partially Implemented / Insecure** | Parses Meta status transitions and appends JSON, but has **no HMAC signature verification**, **path traversal risk**, and **non-atomic read-modify-write**. |
| Security filters (HMAC, SSRF, MIME/size) | **Partially Implemented (partially unwired)** | `verify_meta_signature` is wired in `meta.py` (weakened by fallback secret). `validate_media_url` and `validate_media_payload` in `sanitizer.py` are **never called anywhere in `src/`**. |
| PII masking & correlation tracing | **Partially Implemented (unwired)** | `PIIMaskingFilter`, `ContextCorrelationFilter`, and `TelemetryManager` exist in `src/platform/telemetry/` and pass unit tests, but `TelemetryManager.configure_logging()` is **never called anywhere in `src/`**. |
| Azure Blob Storage integration | **Broken in Cloud** | `BlobStorageRepository` only activates Azure SDK when `AZURE_STORAGE_CONNECTION_STRING` is set, but manifests only inject `STORAGE_ACCOUNT_NAME` (Managed Identity), and `azure-storage-blob` / `azure-identity` are **not in `requirements.txt`**. Silently falls back to local filesystem. |
| Meta WhatsApp outbound client | **Partially Implemented / Broken E2E** | Client handles 24h windowing, templates, markdown conversion, and retries, **but** gateway irreversibly hashes the sender phone into `participant_ref` and worker passes that hash as `to_phone`. Also silently enters `"simulation"` mode returning `"ACCEPTED"` when token is absent. |
| Multimodal Gemini audio/text extraction | **Partially Implemented / Broken for Audio** | Text extraction calls `google-genai` (defaulting to suspicious model name `gemini-3.5-flash-lite`) with regex fallback. **Audio extraction is broken for real WhatsApp messages**: `meta.py` stores `meta://media/{id}`, and `adapter.py` returns hardcoded `b"dummy_audio_bytes"` for `meta://` URLs. |
| Tamil/English templates & Edge TTS | **Partially Implemented** | Templates render without LLM hallucination, but `templates.py` reads `crop`/`variety`/`district` from `explanation.facts` (never populated by `DecisionEngine`). `pipeline.py` drops `source_disclosure`. `TTSAdapter` estimates duration assuming 128kbps (Edge TTS emits ~48kbps). |
| Async worker daemon & lease manager | **Stubbed / Missing Entrypoint** | `WorkerPipeline` and `WorkLeaseManager` exist, **but there is no worker polling loop or entrypoint**. `deploy/azure/worker.yaml` defines no `command`, so it runs `uvicorn src.app:app`. Leases are stored only in an **in-memory dict** (no multi-replica safety). |
| Scheduled ACA Jobs (ingestion, reconciliation, cleanup) | **Mostly Broken** | Only `src/worker/jobs/cleanup.py` has `if __name__ == "__main__":`. Both `src.data.ingestion.runner` and `src.worker.jobs.reconciliation` lack `__main__` blocks, so their ACA jobs exit 0 doing nothing. |
| `AgmarknetAdapter` direct scraper | **Planned / Stubbed** | `src/data/ingestion/adapters.py` unconditionally returns `[]`. |
| Operator DLQ & event replay CLI | **Working** | `src/tools/replay.py` has a working `argparse` CLI (`--list-dlq`, `--replay-dlq`, `--replay-event`). Minor bug: `replay_from_event` drops `conversation_id`/`correlation_id`. |
| Azure IaC & Containerization | **Partially Implemented / Mismatched** | `environment.bicep` only creates the `market` container (comment lists 4). `worker.yaml` lacks a command. `Dockerfile` runs `COPY .env* ./` and launches single-process `uvicorn`. |

### 1.3 Tech Stack & Detected Dependencies

| Layer | Technology | Version / Spec | Notes |
|---|---|---|---|
| Language / Runtime | Python | `3.11-slim` (`Dockerfile`), `3.11+` (`README.md`) | No `.python-version` or `pyproject.toml`. |
| Web Framework | FastAPI + Uvicorn | `fastapi>=0.110.0`, `uvicorn[standard]>=0.28.0` | `gunicorn>=21.2.0` declared but **unused** in `Dockerfile`. |
| Validation / Schemas | Pydantic (v2 API) | `pydantic>=2.7.0` | Uses `@field_validator`, `@model_validator`, `model_dump()`. |
| HTTP Clients | `httpx` + `requests` | `httpx>=0.27.0`, `requests>=2.31.0` | **Two** HTTP libraries used (`httpx` async in Meta client; `requests` sync in data adapter & intelligence adapter). |
| AI / LLM | Google GenAI SDK | `google-genai>=0.1.1` | Default model env: `gemini-3.5-flash-lite` (see Section 5.5). |
| Voice / TTS | `edge-tts` | `edge-tts>=6.1.9` | `gTTS>=2.5.1` declared in `requirements.txt` but **never imported**. |
| Data / Config | `python-dotenv`, `pandas` | `python-dotenv>=1.0.1`, `pandas>=2.2.0` | `pandas>=2.2.0` and `python-multipart>=0.0.9` declared in `requirements.txt` but **never imported** in `src/`. |
| Storage (Target) | Azure Blob Storage | **Missing from `requirements.txt`** | `azure-storage-blob` and `azure-identity` are not installed; `blob_repo.py` does lazy optional import of `azure.storage.blob`. |
| Database | None | N/A | Zero-database design; uses Azure Blob Storage (or `.storage_data/` local filesystem fallback) as event log, inbox queue, dedup index, snapshot store, and media store. |
| Messaging | Meta WhatsApp Cloud API | Graph API `v19.0` (hardcoded default) | Outbound + inbound webhooks + delivery status callbacks. |
| Market Data API | `api.data.gov.in` | Resource `35985678-0d79-46b4-9ed6-6f13308a1d24` | AGMARKNET daily commodity prices. `AgmarknetAdapter` is a stub. |
| Cloud / IaC | Azure Container Apps, Key Vault, Log Analytics, App Insights | Bicep + ACA YAML (`2023-05-01`) | Region: `centralindia` (hardcoded in YAML). Image push via GHCR (`.github/workflows/publish-image.yml`), while ACA YAMLs reference ACR (`${ACR_NAME}.azurecr.io`). |
| Testing | `pytest` + `pyyaml` | **Missing from `requirements.txt`** | Configured via `pytest.ini` + `conftest.py`. No `requirements-dev.txt`. |

---

## 2. Full Directory Tree & Leaf-Node File Inventory

### 2.1 Complete Repository Tree (excluding ignored directories)

```text
Decillium_farmerProduct/
├── .github/
│   ├── ISSUE_TEMPLATE/
│   │   ├── workflows/
│   │   │   └── publish-image.yml          (798 B)   [DUPLICATE/MISPLACED]
│   │   ├── bug-report.md                  (281 B)
│   │   ├── config.yml                     (739 B)
│   │   ├── progress-update.md             (232 B)
│   │   └── proposal-checklist.md          (326 B)
│   └── workflows/
│       └── publish-image.yml              (765 B)
├── deploy/
│   └── azure/
│       ├── jobs/
│       │   ├── cleanup-job.yaml           (1,007 B)
│       │   ├── market-ingestion-job.yaml  (1,205 B)
│       │   └── reconciliation-job.yaml    (1,414 B)
│       ├── environment.bicep              (2,900 B)
│       ├── gateway.yaml                   (2,080 B)
│       └── worker.yaml                    (1,282 B)
├── docs/
│   ├── images/
│   │   ├── architecture.png               (133,254 B)
│   │   └── banner.png                     (6,241,679 B)
│   ├── operations/
│   │   └── DEPLOYMENT_AND_REPLAY.md       (4,331 B)
│   └── README.md                          (12,156 B)
├── output_audio/                          (empty directory)
├── overView/
│   ├── ARCHITECTURE_REVIEW.md             (19,964 B)
│   ├── AZURE_CLOUD_ARCHITECTURE.md        (24,019 B)
│   ├── DATA_LAYER_ARCHITECTURE.md         (19,021 B)
│   ├── DECISION_ENGINE_ARCHITECTURE.md    (13,294 B)
│   ├── FASTAPI_API_GATEWAY_ARCHITECTURE.md (22,933 B)
│   ├── INTELLIGENCE_LAYER_ARCHITECTURE.md (19,888 B)
│   ├── LANGUAGE_LAYER_ARCHITECTURE.md     (14,115 B)
│   ├── META_WHATSAPP_BUSINESS_ARCHITECTURE.md (23,548 B)
│   ├── OPEN_SOURCE_STRATEGY.md            (26,429 B)
│   └── PRODUCTION_ARCHITECTURE_REDESIGN.md (24,812 B)
├── src/
│   ├── __init__.py                        (3 lines)
│   ├── app.py                             (167 lines)
│   ├── channels/
│   │   ├── __init__.py                    (3 lines)
│   │   └── meta/
│   │       ├── __init__.py                (3 lines)
│   │       └── client.py                  (264 lines)
│   ├── contracts/
│   │   ├── __init__.py                    (31 lines)
│   │   ├── domain.py                      (67 lines)
│   │   └── v1/
│   │       ├── __init__.py                (81 lines)
│   │       ├── decision.py                (189 lines)
│   │       ├── events.py                  (56 lines)
│   │       ├── intelligence.py            (76 lines)
│   │       ├── language.py                (43 lines)
│   │       └── market.py                  (67 lines)
│   ├── data/
│   │   ├── __init__.py                    (13 lines)
│   │   ├── reader.py                      (102 lines)
│   │   ├── ingestion/
│   │   │   ├── __init__.py                (13 lines)
│   │   │   ├── adapters.py                (130 lines)
│   │   │   ├── normalizer.py              (164 lines)
│   │   │   └── runner.py                  (205 lines)
│   │   ├── snapshots/
│   │   │   ├── __init__.py                (5 lines)
│   │   │   └── publisher.py               (185 lines)
│   │   └── storage/
│   │       ├── __init__.py                (11 lines)
│   │       └── blob_repo.py               (334 lines)
│   ├── decision_engine/
│   │   ├── __init__.py                    (3 lines)
│   │   └── engine.py                      (408 lines)
│   ├── gateway/
│   │   ├── __init__.py                    (3 lines)
│   │   ├── middleware/
│   │   │   ├── __init__.py                (7 lines)
│   │   │   └── rate_limit.py              (70 lines)
│   │   ├── routes/
│   │   │   ├── __init__.py                (9 lines)
│   │   │   ├── health.py                  (51 lines)
│   │   │   ├── meta.py                    (188 lines)
│   │   │   └── status.py                  (103 lines)
│   │   └── security/
│   │       ├── __init__.py                (39 lines)
│   │       ├── sanitizer.py               (172 lines)
│   │       └── signature.py               (62 lines)
│   ├── intelligence/
│   │   ├── __init__.py                    (8 lines)
│   │   ├── adapter.py                     (217 lines)
│   │   └── validator.py                   (134 lines)
│   ├── language/
│   │   ├── __init__.py                    (9 lines)
│   │   ├── engine.py                      (97 lines)
│   │   ├── templates.py                   (146 lines)
│   │   └── tts.py                         (92 lines)
│   ├── platform/
│   │   ├── __init__.py                    (6 lines)
│   │   ├── storage/
│   │   │   ├── __init__.py                (6 lines)
│   │   │   └── event_store.py             (183 lines)
│   │   └── telemetry/
│   │       ├── __init__.py                (19 lines)
│   │       ├── masking.py                 (86 lines)
│   │       └── tracer.py                  (71 lines)
│   ├── tools/
│   │   ├── __init__.py                    (1 line)
│   │   └── replay.py                      (142 lines)
│   └── worker/
│       ├── __init__.py                    (8 lines)
│       ├── lease_manager.py               (199 lines)
│       ├── pipeline.py                    (178 lines)
│       └── jobs/
│           ├── __init__.py                (3 lines)
│           ├── cleanup.py                 (91 lines)
│           └── reconciliation.py          (135 lines)
├── tests/
│   ├── __init__.py                        (1 line)
│   ├── channels/
│   │   ├── __init__.py                    (1 line)
│   │   ├── test_meta_outbound.py          (161 lines, 8 tests)
│   │   └── test_status_callbacks.py       (96 lines, 1 test)
│   ├── contracts/
│   │   ├── __init__.py                    (1 line)
│   │   └── test_schemas.py                (304 lines, 21 tests)
│   ├── data/
│   │   ├── test_normalization.py          (215 lines, 8 tests)
│   │   └── test_snapshots.py              (158 lines, 7 tests)
│   ├── decision/
│   │   ├── __init__.py                    (1 line)
│   │   └── test_decision_engine.py        (278 lines, 9 tests)
│   ├── fixtures/
│   │   ├── market_records_anomalous.json  (1,112 B)
│   │   ├── market_records_fresh.json      (1,684 B)
│   │   └── market_records_stale.json      (833 B)
│   ├── gateway/
│   │   ├── test_deduplication.py          (99 lines, 1 test)
│   │   ├── test_health.py                 (83 lines, 4 tests)
│   │   └── test_meta_webhook.py           (216 lines, 7 tests)
│   ├── intelligence/
│   │   └── test_intelligence_adapter.py   (115 lines, 6 tests)
│   ├── language/
│   │   └── test_language_tts.py           (118 lines, 7 tests)
│   ├── platform/
│   │   ├── __init__.py                    (1 line)
│   │   ├── test_deployment_validation.py  (95 lines, 4 tests)
│   │   ├── test_replay_tool.py            (122 lines, 3 tests)
│   │   └── test_telemetry.py              (79 lines, 4 tests)
│   ├── security/
│   │   ├── __init__.py                    (1 line)
│   │   └── test_security_filters.py       (146 lines, 17 tests)
│   └── worker/
│       ├── test_lease_manager.py          (112 lines, 5 tests)
│       ├── test_pipeline.py               (121 lines, 3 tests)
│       └── test_reconciliation_job.py     (138 lines, 3 tests)
├── walkthrough/
│   ├── implementation_plan_5              (5,514 B)
│   ├── implementation_plan_6              (5,080 B)
│   ├── walkthrough.md                     (5,797 B)
│   ├── walkthrough_1-6                    (12,097 B)
│   ├── walkthrough_4.md                   (5,722 B)
│   ├── walkthrough_5                      (6,110 B)
│   ├── walkthrough_7                      (5,835 B)
│   └── walkthrough_8                      (4,931 B)
├── .dockerignore                          (103 B)
├── .gitignore                             (664 B)
├── conftest.py                            (225 B)
├── Dockerfile                             (932 B)
├── LICENSE                                (1,115 B)
├── MILESTONES.md                          (2,421 B)
├── PRODUCTION_RCA_REPORT.md               (11,096 B)
├── PROPOSAL.md                            (11,566 B)
├── pytest.ini                             (256 B)
├── README.md                              (5,670 B)
└── requirements.txt                       (478 B)
```

### 2.2 Leaf-Node Inventory — Application Source (`src/`)

#### Root & App Entrypoint

| Path | Responsibility | Key Symbols / Endpoints | Internal Imports | External Deps | Status |
|---|---|---|---|---|---|
| `src/__init__.py` | Package marker. | Docstring only. | None | None | `active` |
| `src/app.py` (167 L) | FastAPI app factory, env config, logging setup, router registration, static `/audio` server & legacy health routes. | `Config`, `RequestIdFilter`, `app`, `GET /audio/{filename}`, `GET /`, `GET /health`, `GET /favicon.ico`, `__main__` (`uvicorn.run`). | `src.gateway.routes.{health_router, meta_router, status_router}` | `fastapi`, `python-dotenv`, `uvicorn` (in `__main__`) | `partial` (reads `APP_ENV`/`FLASK_ENV` not `ENVIRONMENT`; `RequestIdFilter` only on module logger; duplicate `Response` import; unused `uuid`, `Optional`, `Request`; `os.makedirs` at import time conflicts with `readOnlyRootFilesystem`) |

#### Contracts (`src/contracts/`)

| Path | Responsibility | Key Symbols | Internal Imports | External Deps | Status |
|---|---|---|---|---|---|
| `src/contracts/__init__.py` (31 L) | Re-exports domain enums/models. | `__all__` (14 symbols). | `src.contracts.domain` | None | `active` (compat shim) |
| `src/contracts/domain.py` (67 L) | Backward-compatibility re-export shim for legacy imports. | `__all__` (27 symbols). | `src.contracts.v1` | None | `unused/orphan` (zero internal callers found in `src/` or `tests/`) |
| `src/contracts/v1/__init__.py` (81 L) | Canonical v1 contract barrel export. | `__all__` (28 symbols). | `.events`, `.intelligence`, `.market`, `.decision`, `.language` | None | `active` |
| `src/contracts/v1/events.py` (56 L) | Lifecycle status & inbound event schemas. | `ProcessingStatus`, `InboundInput`, `CanonicalInboundMessage`, `EventEnvelope`. | None | `pydantic` | `active` |
| `src/contracts/v1/intelligence.py` (76 L) | Extraction request/response contracts with fail-closed validator. | `ExtractionIntent`, `IntelligenceInput`, `IntelligenceOutput` (`validate_positive_price`, `validate_known_unit`, `validate_intent_and_missing_fields`). | None | `pydantic` | `active` |
| `src/contracts/v1/market.py` (67 L) | Market observation, aggregate, and snapshot schemas. | `DataFreshnessState`, `FreshnessStatus` (alias), `MarketObservation`, `MarketAggregates`, `MarketDataSnapshot`, `MarketSnapshot` (alias). | None | `pydantic` | `active` |
| `src/contracts/v1/decision.py` (189 L) | Decision engine I/O contracts, monetary/quantity VOs, legacy compat shim. | `ActionType`, `DecisionAction` (alias), `RiskLevel`, `ConfidenceBand`, `ReasonCode`, `Money`, `Quantity`, `DecisionExplanation`, `DecisionInput`, `ConfidenceStr`, `DecisionOutput` (`populate_legacy_fields`). | `src.contracts.v1.market.MarketDataSnapshot` | `pydantic` | `active` (contains `ConfidenceStr` hack & legacy fields referencing deleted `src/main.py` / `src/response_generation_layer.py`) |
| `src/contracts/v1/language.py` (43 L) | Localization & TTS I/O contracts. | `FallbackStatus`, `LanguageInput`, `LanguageOutput`. | None | `pydantic` | `active` |

#### Gateway (`src/gateway/`)

| Path | Responsibility | Key Symbols / Endpoints | Internal Imports | External Deps | Status |
|---|---|---|---|---|---|
| `src/gateway/__init__.py` (3 L) | Package marker. | Docstring only. | None | None | `active` |
| `src/gateway/middleware/__init__.py` (7 L) | Re-exports rate limiter symbols. | `RateLimiter`, `default_rate_limiter`, `check_rate_limit`. | `.rate_limit` | None | `active` |
| `src/gateway/middleware/rate_limit.py` (70 L) | Thread-safe in-memory sliding-window rate limiter. | `RateLimiter` (`is_allowed`, `clear`), `default_rate_limiter` (30/60s), `check_rate_limit`. | None | `fastapi`, `threading`, `time` | `partial` (in-memory per-replica only; keys never evicted → unbounded growth; unused `Request` import) |
| `src/gateway/routes/__init__.py` (9 L) | Re-exports FastAPI routers. | `health_router`, `meta_router`, `status_router`. | `.health`, `.meta`, `.status` | None | `active` |
| `src/gateway/routes/health.py` (51 L) | K8s/ACA liveness & readiness probes. | `get_event_store`, `GET /api/v1/health/live`, `GET /api/v1/health/ready`. | `src.platform.storage.event_store.EventStore` | `fastapi`, `pydantic` (unused `BaseModel`) | `partial` (writes probe blob on every `/ready` call; false-positive ready on local fallback) |
| `src/gateway/routes/meta.py` (188 L) | Meta WhatsApp webhook handshake & signed message ingress. | `get_event_store`, `GET /api/v1/channels/meta-whatsapp/webhook`, `POST /api/v1/channels/meta-whatsapp/webhook`. | `src.contracts.v1`, `src.gateway.security.signature`, `src.gateway.middleware.rate_limit`, `src.platform.storage.event_store` | `fastapi`, `hashlib`, `json`, `uuid` | `partial` (CRITICAL: fallback secrets `"test_meta_app_secret"` & `"default_verify_token"`, debug PII logs, hashes away phone number needed for replies, only handles `entry[0].changes[0].messages[0]`, unused `ProcessingStatus`) |
| `src/gateway/routes/status.py` (103 L) | Meta outbound delivery status callback handler. | `get_repository`, `_get_date_tuple`, `_append_status_transition`, `POST /api/v1/channels/meta-whatsapp/status`. | `src.data.storage.blob_repo.{BlobStorageRepository, BlobPathBuilder}` | `fastapi`, `pydantic` (unused `BaseModel`) | `partial` (NO HMAC signature verification; path traversal via `identifier`; non-atomic RMW; unused `BlobPathBuilder`, `Response`, `Optional`, `List`) |
| `src/gateway/security/__init__.py` (39 L) | Barrel export for security utilities. | Exceptions, `verify_meta_signature`, `validate_media_url`, `validate_media_payload`, constants. | `.signature`, `.sanitizer` | None | `active` |
| `src/gateway/security/signature.py` (62 L) | HMAC-SHA256 Meta webhook signature verification. | `SecurityError`, `SignatureVerificationError`, `SecurityConfigurationError`, `verify_meta_signature`. | None | `hmac`, `hashlib` (unused `base64`, `Dict`, `Any`) | `active` (clean fail-closed logic, undermined by caller fallback in `meta.py`) |
| `src/gateway/security/sanitizer.py` (172 L) | SSRF URL allowlist/DNS checks & audio MIME/size validator. | `SSRFProtectionError`, `MediaValidationError`, `DEFAULT_APPROVED_CDN_DOMAINS`, `ALLOWED_AUDIO_MIME_TYPES`, `MAX_MEDIA_SIZE_BYTES`, `is_ip_address`, `is_private_or_restricted_ip`, `is_allowed_domain`, `validate_media_url`, `validate_media_payload`. | `src.gateway.security.signature.SecurityError` | `ipaddress`, `socket`, `urllib.parse` | `unused/orphan` in `src/` (tested in `tests/security/`, **never invoked by any runtime code**; MIME list drifts from `src/app.py`) |

#### Platform Infrastructure (`src/platform/`)

| Path | Responsibility | Key Symbols | Internal Imports | External Deps | Status |
|---|---|---|---|---|---|
| `src/platform/__init__.py` (6 L) | Re-exports `EventStore`. | `EventStore`, `EventStoreError`. | `.storage.event_store` | None | `active` |
| `src/platform/storage/__init__.py` (6 L) | Re-exports `EventStore`. | `EventStore`, `EventStoreError`. | `.event_store` | None | `active` |
| `src/platform/storage/event_store.py` (183 L) | Durable event log (`events/`), inbox enqueue (`inbox/`), provider dedup index (`index/providers/`), readiness probe. | `EventStoreError`, `EventStore` (`event_blob_path`, `inbox_blob_path`, `provider_index_blob_path`, `check_duplicate`, `persist_inbound_message`, `get_inbox_item`, `is_healthy`). | `src.contracts.v1`, `src.data.storage.blob_repo.{BlobStorageRepository, StorageError}` | stdlib only | `partial` (non-atomic 3-blob write; check-then-act race; unused `os`, `List`, `StorageError`; no path sanitization on `provider_message_id`; mutates storage in `is_healthy()`) |
| `src/platform/telemetry/__init__.py` (19 L) | Re-exports masking & tracing helpers. | `mask_phone_number`, `mask_sensitive_payload`, `PIIMaskingFilter`, `TelemetryManager`, `ContextCorrelationFilter`, `correlation_ctx`. | `.masking`, `.tracer` | None | `active` |
| `src/platform/telemetry/masking.py` (86 L) | Regex phone masking, recursive secret/bytes redaction, logging filter. | `PHONE_REGEX`, `SECRET_KEYS`, `PHONE_KEYS`, `mask_phone_number`, `mask_sensitive_payload`, `PIIMaskingFilter`. | None | `re`, `logging` | `unused/orphan` in runtime (`PIIMaskingFilter` never attached at startup; `filter()` doesn't redact `SECRET_KEYS` in `record.msg`) |
| `src/platform/telemetry/tracer.py` (71 L) | `ContextVar`-based correlation ID propagation & logging setup. | `correlation_ctx`, `ContextCorrelationFilter`, `TelemetryManager` (`set_trace_context`, `get_trace_context`, `clear_trace_context`, `configure_logging`). | `src.platform.telemetry.masking.{mask_sensitive_payload (unused), PIIMaskingFilter}` | `contextvars`, `logging` | `unused/orphan` in runtime (`configure_logging` & `set_trace_context` never called in `src/`) |

#### Data Layer (`src/data/`)

| Path | Responsibility | Key Symbols | Internal Imports | External Deps | Status |
|---|---|---|---|---|---|
| `src/data/__init__.py` (13 L) | Data package barrel exports. | `BlobPathBuilder`, `BlobStorageRepository`, `StorageError`, `MarketSnapshotReader`, `IngestionRunner`, `SnapshotPublisher`. | `.storage.blob_repo`, `.reader`, `.ingestion.runner`, `.snapshots.publisher` | None | `active` |
| `src/data/reader.py` (102 L) | Read-only snapshot accessor with 60s in-memory TTL cache. | `MarketSnapshotReader` (`get_latest_snapshot`, `invalidate_cache`, `_create_unavailable_snapshot`). | `src.contracts.v1`, `src.data.storage.blob_repo` | `time`, `logging` | `active` (cache not thread-safe, unbounded) |
| `src/data/storage/__init__.py` (11 L) | Storage barrel exports. | `StorageError`, `BlobPathBuilder`, `BlobStorageRepository`. | `.blob_repo` | None | `active` |
| `src/data/storage/blob_repo.py` (334 L) | Path builder + multi-backend repository (in-memory, Azure Blob SDK, local filesystem). | `StorageError`, `BlobPathBuilder` (9 path builders), `BlobStorageRepository` (`save_json`, `load_json`, `exists`, `list_blobs`, `save_bytes`, `load_bytes`, `delete_blob`, `generate_sas_url`, `clear`). | None | Optional `azure.storage.blob` (not in `requirements.txt`), `base64` | `partial` (connection-string-only Azure auth; no Managed Identity; silent FS fallback; mock SAS URL; FS path traversal; sync I/O; prefix listing bug on FS) |
| `src/data/ingestion/__init__.py` (13 L) | Ingestion barrel exports. | Adapters, normalizer, runner. | `.adapters`, `.normalizer`, `.runner` | None | `active` |
| `src/data/ingestion/adapters.py` (130 L) | Abstract source adapter + `data.gov.in` client + AGMARKNET stub. | `IngestionAdapterError`, `BaseSourceAdapter`, `DataGovInAdapter`, `AgmarknetAdapter`. | None | `requests` | `partial` (`DataGovInAdapter` reads `DATA_GOV_API_KEY` vs YAML's `DATA_GOV_IN_API_KEY`; `AgmarknetAdapter` is a pure **stub** returning `[]`) |
| `src/data/ingestion/normalizer.py` (164 L) | Variety synonym mapping, date parser, fingerprint generator, record validator. | `RecordNormalizationError`, `MarketRecordNormalizer` (`VARIETY_SYNONYMS`, `normalize_variety`, `parse_arrival_date`, `generate_fingerprint`, `normalize_record`). | `src.contracts.v1.MarketObservation` | `re`, `datetime` | `active` (substring match bug; NaN/Inf & min>max unchecked; defaults missing variety to `"Finger"` via caller; duplicates `validator.py` map) |
| `src/data/ingestion/runner.py` (205 L) | End-to-end market ingestion orchestrator (fetch → raw → normalize/quarantine → curated → snapshot). | `IngestionRunner` (`run_ingestion`). | `src.contracts.v1`, `src.data.storage.blob_repo`, `src.data.ingestion.{adapters, normalizer}`, `src.data.snapshots.publisher` | `uuid`, `datetime`, `logging` (unused `os`, `MarketDataSnapshot`) | `partial` (**missing `__main__`** so ACA job does nothing; snapshots built from current batch only instead of curated history; failed fetch overwrites snapshot with `UNAVAILABLE`) |
| `src/data/snapshots/__init__.py` (5 L) | Snapshots barrel export. | `SnapshotPublisher`. | `.publisher` | None | `active` |
| `src/data/snapshots/publisher.py` (185 L) | Statistical aggregates (median/mean/min/max/CV/trend), freshness SLA evaluation, dual blob publish. | `SnapshotPublisher` (`FRESHNESS_SLA_HOURS=72`, `MIN_DISTINCT_DATES_FOR_FRESH=3`, `build_snapshot`, `publish`). | `src.contracts.v1`, `src.data.storage.blob_repo` | `statistics`, `datetime`, `uuid` | `active` (future dates pass freshness check; writes `latest.json` before versioned blob; `observed_at` set to today when 0 obs) |

#### Intelligence, Decision, Language, Channels

| Path | Responsibility | Key Symbols | Internal Imports | External Deps | Status |
|---|---|---|---|---|---|
| `src/intelligence/__init__.py` (8 L) | Intelligence barrel exports. | `DeterministicValidator`, `GeminiIntelligenceAdapter`, `IntelligenceAdapterError`. | `.validator`, `.adapter` | None | `active` |
| `src/intelligence/adapter.py` (217 L) | Multimodal Gemini audio/text extraction + media streaming + regex fallback. | `IntelligenceAdapterError`, `GeminiIntelligenceAdapter` (`SYSTEM_INSTRUCTION`, `fetch_and_store_media`, `extract_from_text`, `extract_from_audio`, `process_input`, `_heuristic_extraction`). | `src.contracts.v1`, `src.intelligence.validator`, `src.data.storage.blob_repo` | `google-genai`, `requests` (unused `io`, `Dict`, `Any`, `ExtractionIntent`) | `partial` (`meta://` returns `b"dummy_audio_bytes"`; SSRF validator unwired; debug `logger.warning`s; no timeout/retry on Gemini; swallows JSON errors; suspicious `gemini-3.5-flash-lite` default) |
| `src/intelligence/validator.py` (134 L) | Deterministic post-validation of LLM extraction dicts. | `DeterministicValidator` (`VARIETY_MAP`, `normalize_variety`, `normalize_price`, `validate`). | `src.contracts.v1`, `src.data.ingestion.normalizer.MarketRecordNormalizer` (**unused**) | `re` | `partial` (duplicates & diverges from `normalizer.VARIETY_SYNONYMS`; broken `if/else` ignores `UNSUPPORTED` intent; hardcodes `"Erode"`; fragile regex price cleaning) |
| `src/decision_engine/__init__.py` (3 L) | Decision engine barrel export. | `DecisionEngine`, `DecisionEngineError`. | `.engine` | None | `active` |
| `src/decision_engine/engine.py` (408 L) | Pure deterministic price evaluation engine with evidence gate, scoring, confidence caps, risk, explainability. | `DecisionEngineError`, `DecisionEngine` (`POLICY_VERSION="1.0.0"`, `SELL_THRESHOLD_RATIO=0.90`, `NEGOTIATE_THRESHOLD_RATIO=0.80`, `evaluate`, `evaluate_legacy`). | `src.contracts.v1` | `uuid`, `datetime`, `statistics`, `logging` | `active` (duplicate threshold constants; `OFFER_MATERIALLY_LOW` never emitted; no unit conversion; `facts` omits `crop`/`variety`/`district`; dead `c_comp` branch; `evaluate_legacy` uses local `date.today()`) |
| `src/language/__init__.py` (9 L) | Language barrel exports. | `LanguageTemplateEngine`, `TTSAdapter`, `LanguageEngine`. | `.templates`, `.tts`, `.engine` | None | `active` |
| `src/language/templates.py` (146 L) | Deterministic Tamil (`ta-IN`) & English (`en-IN`) response & clarification templates. | `LanguageTemplateEngine` (`render_decision_response`, `render_clarification_response`). | `src.contracts.v1` | None | `partial` (reads `crop`/`variety`/`district` from `explanation.facts` instead of `evidence` → always defaults to Turmeric/Finger/Erode; unused imports) |
| `src/language/tts.py` (92 L) | Async Edge TTS streaming directly to Blob Storage with timeout & graceful `TEXT_ONLY` fallback. | `TTSAdapter` (`VOICE_MAP`, `synthesize_to_storage`). | `src.contracts.v1`, `src.data.storage.blob_repo` | `edge-tts` (lazy import; unused `os`, `uuid`) | `partial` (sync `save_bytes` inside `async def`; inaccurate 128kbps duration estimate; hardcoded male voices only) |
| `src/language/engine.py` (97 L) | Orchestrates template rendering + optional TTS synthesis. | `LanguageEngine` (`render_decision`, `render_clarification`). | `src.contracts.v1`, `.templates`, `.tts`, `src.data.storage.blob_repo` | `uuid`, `logging` (unused `Tuple`) | `partial` (`render_clarification` discards TTS fallback status) |
| `src/channels/__init__.py` (3 L) | Package marker. | Docstring only. | None | None | `active` |
| `src/channels/meta/__init__.py` (3 L) | Meta channel barrel export. | `MetaWhatsAppClient`, `MetaDeliveryError`. | `.client` | None | `active` |
| `src/channels/meta/client.py` (264 L) | Async Meta Graph API outbound client (24h window, templates, dual text+audio dispatch, retries). | `MetaDeliveryError`, `MetaWhatsAppClient` (`messages_endpoint`, `format_whatsapp_text`, `is_within_24h_window`, `_post_with_retry`, `send_message`). | None | `httpx` (unused `time` import, unused `media_type` & `correlation_id` params) | `partial` (silent simulation mode when token missing; outdated `v19.0`; `"mock_phone_number_id"` default; logs raw phone numbers; no jitter despite docstring; `float(Retry-After)` fragile; per-call `AsyncClient`) |

#### Worker, Jobs & Operator Tools (`src/worker/`, `src/tools/`)

| Path | Responsibility | Key Symbols | Internal Imports | External Deps | Status |
|---|---|---|---|---|---|
| `src/worker/__init__.py` (8 L) | Worker barrel exports. | `WorkLeaseManager`, `LeaseError`, `WorkerPipeline`. | `.lease_manager`, `.pipeline` | None | `active` |
| `src/worker/lease_manager.py` (199 L) | Scans `inbox/`, acquires/renews leases in `work/active/`, completes or dead-letters items. | `LeaseError`, `WorkLeaseManager` (`scan_inbox`, `lease_work_item`, `renew_lease`, `complete_work_item`, `dead_letter_work_item`). | `src.data.storage.blob_repo` (unused `StorageError`, `os` used) | `uuid`, `time`, `datetime` | `partial` (in-memory `_active_leases` dict has zero cross-replica coordination; no lease ownership check on complete/DLQ; debug `logger.warning`s; no FIFO ordering) |
| `src/worker/pipeline.py` (178 L) | 6-stage message orchestrator: extract → clarify → snapshot → decide → localize/TTS → Meta send. | `WorkerPipeline` (`_dispatch_outbound`, `process_work_item`). | `src.contracts.v1`, `src.intelligence.adapter`, `src.decision_engine.engine`, `src.data.reader`, `src.language.engine`, `src.channels.meta.client`, `src.data.storage.blob_repo` | `logging` (unused `Tuple`, `MarketDataSnapshot`) | `partial` (no daemon runner calls it; passes hashed `participant_ref` as `to_phone` with dummy `+919876543210` fallback; drops `source_disclosure`; defaults missing variety to `"Finger"` & price to `1.0`; sync Gemini inside `async def`; instantiates `DecisionEngine()` per call) |
| `src/worker/jobs/__init__.py` (3 L) | Jobs barrel export (omits `CleanupJob`). | `ReconciliationJob`. | `.reconciliation` | None | `partial` |
| `src/worker/jobs/reconciliation.py` (135 L) | Recovers orphaned inbox items (>10m), tracks attempts, routes poison items to DLQ. | `ReconciliationJob` (`is_orphan`, `run_reconciliation`). | `src.data.storage.blob_repo`, `src.worker.lease_manager`, `src.worker.pipeline` | `logging`, `datetime` (unused `time`, `List`) | `partial` (**missing `__main__`** so ACA job exits 0 without running; debug `logger.warning("WORKER STARTED")`; `attempt` increments non-atomically) |
| `src/worker/jobs/cleanup.py` (91 L) | Purges `media/` >30 days & expired `work/active/` leases >1h. | `CleanupJob` (`run_cleanup`), `main`, `__main__`. | `src.data.storage.blob_repo` | `logging`, `datetime` (unused `os`, `time`, `List`) | `active` (uses `print()`, brittle path segment index parsing) |
| `src/tools/__init__.py` (1 L) | Package marker. | Comment only. | None | None | `active` |
| `src/tools/replay.py` (142 L) | Operator CLI to list DLQ and replay DLQ/historical events back into `inbox/`. | `EventReplayManager` (`list_dead_letters`, `replay_dead_letter`, `replay_from_event`), `main`, `__main__`. | `src.data.storage.blob_repo` | `argparse`, `datetime`, `logging` (unused `sys`, `json`) | `active` (`replay_from_event` drops `conversation_id`/`correlation_id`; uses `print()`) |

### 2.3 Non-Source File Inventory (Configs, Deploy, CI/CD, Tests, Docs)

| Path | Responsibility | Status |
|---|---|---|
| `requirements.txt` | Python deps (lower-bounded `>=`, no upper bounds, no lockfile; missing `azure-storage-blob`, `azure-identity`, `pytest`, `pyyaml`; unused `pandas`, `gTTS`, `gunicorn`, `python-multipart`). | `partial` |
| `Dockerfile` | `python:3.11-slim`, installs `ca-certificates` + `ffmpeg`, `COPY .env* ./` (risk), runs `uvicorn src.app:app`. | `partial` |
| `.dockerignore` | Excludes `.env`, `tests/`, `data/`, `output_audio/`, `.git`, etc. (does **not** exclude `.env.*`!). | `partial` |
| `.gitignore` | Standard Python ignores; ignores `.env`, `*.env`, `.env.*` (except `.env.example`). | `active` |
| `pytest.ini` | Lists 10 explicit `testpaths` directories, `addopts = -v`. | `active` |
| `conftest.py` | Inserts project root into `sys.path`. No shared fixtures. | `active` |
| `LICENSE` | MIT License (`2026 GDG Coimbatore — Tech for Good 2026`). | `active` |
| `.github/workflows/publish-image.yml` | Builds & pushes `ghcr.io/decillium/ermozhi:v1.0.0` (hardcoded tag, no tests/lint/SHA tag). | `partial` |
| `.github/ISSUE_TEMPLATE/workflows/publish-image.yml` | **Duplicate misplaced copy** of `publish-image.yml` (CRLF line endings). Ignored by GitHub Actions. | `unused/orphan` |
| `.github/ISSUE_TEMPLATE/{bug-report.md, progress-update.md, proposal-checklist.md, config.yml}` | Hackathon issue templates (links still point to `hunger-team-382-ai-fortune`). | `active` (stale URLs) |
| `deploy/azure/environment.bicep` | Provisions Log Analytics, App Insights, ACA Env, Key Vault (RBAC + purge protection), StorageV2 (`market` container ONLY; missing `media`, `events`, `work`). | `partial` |
| `deploy/azure/gateway.yaml` | ACA app `ermozhi-gateway` (`minReplicas: 0`, `readOnlyRootFilesystem: true`, `ENVIRONMENT=production`, `STORAGE_ACCOUNT_NAME`, Key Vault secret refs). | `partial` |
| `deploy/azure/worker.yaml` | ACA app `ermozhi-worker` (**missing `command`**, so runs FastAPI gateway instead of worker; no probes). | `partial` / broken |
| `deploy/azure/jobs/market-ingestion-job.yaml` | Cron `0 6-18/1 * * *`, runs `python -m src.data.ingestion.runner` (no `__main__`), injects `DATA_GOV_IN_API_KEY` (mismatch!). | `partial` / broken |
| `deploy/azure/jobs/reconciliation-job.yaml` | Cron `*/15 * * * *`, runs `python -m src.worker.jobs.reconciliation` (no `__main__`). | `partial` / broken |
| `deploy/azure/jobs/cleanup-job.yaml` | Cron `0 2 * * *`, runs `python -m src.worker.jobs.cleanup` (has `__main__`; `RETENTION_DAYS="30"` never read by `CleanupJob.main()`!). | `partial` |
| `tests/fixtures/market_records_{fresh,stale,anomalous}.json` | Sample AGMARKNET-shaped JSON payloads. **Note:** none of the tests actually load these 3 fixture files from disk! | `unused/orphan` |
| `tests/*` (18 `test_*.py`, 118 test defs) | Unit & component tests across all 10 layers using in-memory `BlobStorageRepository` and mocks. | `active` (mask several E2E bugs; see Section 5.5) |
| `README.md` | Truncated at Step 1; SDG badge says Goal 3 while text says Goal 2 & 8; placeholder URLs (`your-demo-link.com`, `your-org/your-repo`). | `partial` |
| `PROPOSAL.md` | Hackathon ideation proposal (AI Fortune Team-382). | `active` (historical) |
| `MILESTONES.md` | Hackathon weekend checklist (3 items unchecked: 20 real records, pushed, deployed). | `active` (historical) |
| `PRODUCTION_RCA_REPORT.md` | Prior RCA (2026-10-06) documenting storage, worker, reconciliation, and hashed-phone blockers + debug logging applied. | `active` |
| `docs/README.md` | Hackathon pitch/overview describing older 4-layer CSV/gTTS architecture (`70%/78%` thresholds). | `active` (stale) |
| `docs/operations/DEPLOYMENT_AND_REPLAY.md` | Runbook for ACA deploy, RBAC, replay CLI, PII masking, alerts (overstates current impl). | `active` (partially stale) |
| `docs/images/{architecture.png, banner.png}` | Documentation visuals (`banner.png` is **6.2 MB**!). | `active` |
| `overView/*.md` (10 files, ~205 KB) | Extensive proposed redesign/architecture docs (generated design blueprints, not current implementation). | `active` (reference) |
| `walkthrough/*` (8 files, ~51 KB) | Phase 1–8 migration walkthroughs & implementation plans (inconsistent filenames without `.md` extension on 5 files). | `active` (historical) |
| `output_audio/` | Empty local directory for `/audio/{filename}`. | `active` (empty) |

---

## 3. Architecture & Dependency Graph

### 3.1 High-Level Component Architecture (Actual vs. Intended)

```mermaid
flowchart TB
    subgraph External["External Services"]
        MetaIn["Meta WhatsApp Cloud API (Inbound Webhook)"]
        MetaOut["Meta Graph API v19.0 (Outbound)"]
        DataGov["data.gov.in API (AGMARKNET)"]
        Gemini["Google Gemini API (google-genai)"]
        EdgeTTS["Microsoft Edge TTS (Network)"]
    end

    subgraph Gateway["API Gateway (src/app.py + src/gateway/)"]
        App["src/app.py (FastAPI)"]
        MetaRoute["routes/meta.py"]
        StatusRoute["routes/status.py"]
        HealthRoute["routes/health.py"]
        Sig["security/signature.py"]
        Sanitizer["security/sanitizer.py (UNWIRED)"]
        RL["middleware/rate_limit.py (in-memory)"]
    end

    subgraph Platform["Platform Layer (src/platform/)"]
        EventStore["storage/event_store.py"]
        Telemetry["telemetry/{masking,tracer}.py (UNWIRED)"]
    end

    subgraph Storage["Storage Layer (src/data/storage/)"]
        BlobRepo["blob_repo.py (BlobStorageRepository)"]
        AzureOrFS[("Azure Blob ('market') OR local .storage_data/")]
    end

    subgraph Data["Data Pipeline (src/data/)"]
        Adapters["ingestion/adapters.py (DataGovIn / stub Agmarknet)"]
        Normalizer["ingestion/normalizer.py"]
        Runner["ingestion/runner.py (NO __main__)"]
        Publisher["snapshots/publisher.py"]
        Reader["reader.py (in-memory TTL cache)"]
    end

    subgraph Worker["Worker & Jobs (src/worker/ + src/tools/)"]
        Lease["lease_manager.py (in-memory locks)"]
        Pipeline["pipeline.py (NO daemon loop)"]
        Recon["jobs/reconciliation.py (NO __main__)"]
        Cleanup["jobs/cleanup.py (__main__)"]
        Replay["tools/replay.py (CLI __main__)"]
    end

    subgraph Domain["Core Domain Layers"]
        Intel["intelligence/{adapter,validator}.py"]
        Dec["decision_engine/engine.py (PURE)"]
        Lang["language/{engine,templates,tts}.py"]
        MetaClient["channels/meta/client.py"]
    end

    MetaIn -->|"signed POST / GET"| MetaRoute
    MetaIn -.->|"unsigned POST"| StatusRoute
    App --> MetaRoute
    App --> StatusRoute
    App --> HealthRoute
    MetaRoute --> Sig
    MetaRoute --> RL
    MetaRoute --> EventStore
    HealthRoute --> EventStore
    StatusRoute -->|"bypasses EventStore"| BlobRepo
    EventStore --> BlobRepo
    BlobRepo --> AzureOrFS

    Runner --> Adapters --> DataGov
    Runner --> Normalizer
    Runner --> Publisher --> BlobRepo
    Runner --> BlobRepo

    Recon --> Lease --> BlobRepo
    Recon --> Pipeline
    Cleanup --> BlobRepo
    Replay --> BlobRepo

    Pipeline --> Intel --> Gemini
    Intel -->|"meta:// stub bytes"| BlobRepo
    Pipeline --> Reader --> BlobRepo
    Pipeline --> Dec
    Pipeline --> Lang --> EdgeTTS
    Lang --> BlobRepo
    Pipeline -.->|"sends hashed participant_ref!"| MetaClient --> MetaOut
```

### 3.2 Circular Imports & Layering Analysis

- **Circular imports:** **0 detected.** The dependency graph is a strict DAG. `src/contracts/v1/decision.py` depends only on `src/contracts/v1/market.py`, and all domain modules depend downward on `contracts/v1` and `data/storage/blob_repo.py`.
- **Layering inversions & boundary violations:**
  1. `src/platform/storage/event_store.py` imports concrete `BlobStorageRepository` from `src/data/storage/blob_repo.py` — platform infrastructure depends downward on a domain package (`data`).
  2. `src/intelligence/validator.py:5` imports `MarketRecordNormalizer` from `src/data/ingestion/normalizer.py` (unused cross-layer dependency).
  3. `src/gateway/routes/status.py` bypasses `EventStore` and writes directly to `BlobStorageRepository` with a hardcoded path format duplicating `BlobPathBuilder.event_status_path()`.
  4. `src/worker/pipeline.py`, `src/intelligence/adapter.py`, `src/language/engine.py`, `src/language/tts.py`, `src/worker/lease_manager.py`, `src/worker/jobs/cleanup.py`, and `src/tools/replay.py` all couple directly to the concrete `BlobStorageRepository` class (no `Protocol`/`ABC`).

### 3.3 Global Mutable State, Tight Coupling & Leaky Abstractions

- **Global mutable state:**
  - `src/gateway/middleware/rate_limit.py:53` — module-level `default_rate_limiter = RateLimiter(30, 60)` holding an unbounded `_windows: Dict[str, List[float]]`.
  - `src/platform/telemetry/tracer.py:8` — module-level `correlation_ctx: ContextVar`.
  - `src/app.py:74` — module-level side effect `os.makedirs(Config.AUDIO_OUTPUT_DIR, exist_ok=True)` executed on import.
  - `src/app.py:50-70` — `Config` evaluates `os.getenv(...)` once at import time (cannot be refreshed cleanly in tests without reloading module).
  - `src/app.py:83-94` — global `logging.basicConfig(...)` mutates root logger at import time.
  - `src/worker/lease_manager.py:34` — instance-level in-memory `_active_leases` treated as a distributed lock across replicas.
- **Tight coupling:**
  - `src/worker/pipeline.py:152` instantiates `DecisionEngine()` directly inside `process_work_item()` (no DI).
  - `src/gateway/routes/health.py:12` & `meta.py:31` & `status.py:15` instantiate brand-new `EventStore()` / `BlobStorageRepository()` on **every HTTP request** (re-creating `BlobServiceClient` each time if Azure were connected!).
  - `src/intelligence/adapter.py:55` creates `genai.Client` eagerly in `__init__`.
- **Leaky abstractions:**
  - `ConfidenceStr(str)` (`src/contracts/v1/decision.py:100`) subclasses `str` while implementing `__getitem__("value"|"band"|"caps_applied")` and `.get()`, paired with `confidence: Any` on `DecisionOutput`. When serialized with `model_dump_json()`, Pydantic treats it as a plain string and **silently drops** `value`, `band`, and `caps_applied`!
  - `DecisionOutput` embeds legacy fields (`decision`, `offer_price`, `reference_price`, `difference_pct`, `reason`) for deleted modules (`src/main.py`, `src/response_generation_layer.py`).
  - `BlobStorageRepository` silently switches between Azure Blob, local filesystem, and in-memory dict, and returns fake URLs (`https://storage.ermozhi.azure.com/...?token=mock_sas_1h`) instead of failing fast.
  - `MetaWhatsAppClient` silently fakes delivery (`"status": "ACCEPTED", "mode": "simulation"`) when `META_ACCESS_TOKEN` is missing.
  - `GeminiIntelligenceAdapter.fetch_and_store_media` returns `b"dummy_audio_bytes"` for `meta://` / `blob://` refs instead of resolving them or raising an error.

---

## 4. End-to-End Execution & Data Flows

### 4.1 Entry Points Traced End-to-End

1. **`GET /api/v1/channels/meta-whatsapp/webhook`** (`src/gateway/routes/meta.py:35`)
   - Reads `hub.mode`, `hub.verify_token`, `hub.challenge`.
   - Compares against `META_VERIFY_TOKEN` → fallback `META_APP_SECRET` → fallback `"default_verify_token"` using non-constant-time `==`.
   - Returns `200 PlainTextResponse(hub_challenge)` or `403`.

2. **`POST /api/v1/channels/meta-whatsapp/webhook`** (`src/gateway/routes/meta.py:59`)
   - Logs raw body (up to 500 chars) and signature header at `WARNING`.
   - Reads `META_APP_SECRET` (fallback `"test_meta_app_secret"`!) → calls `verify_meta_signature()` (HMAC-SHA256 + `hmac.compare_digest`).
   - Parses JSON → reads **only** `entry[0].changes[0].value.messages[0]` (drops batched messages; ignores `statuses` field).
   - Rate-limits on `meta:{sender_phone}` via in-memory `default_rate_limiter`.
   - Hashes `sender_phone` via SHA-256 truncated to 16 hex chars → `participant_ref` (**original phone number is discarded!**).
   - Builds `CanonicalInboundMessage` (`media_ref=f"meta://media/{media_id}"` for audio; `kind="text"` for text; `locale_hint="ta-IN"` hardcoded).
   - Calls sync `EventStore.persist_inbound_message()`:
     1. Checks `index/providers/{provider}/{provider_message_id}.json` (non-atomic check-then-act).
     2. Writes `events/{YYYY}/{MM}/{DD}/{message_id}.json` (`EventEnvelope`).
     3. Writes `inbox/{message_id}.json` (work item dict).
     4. Writes `index/providers/{provider}/{provider_message_id}.json`.
   - Returns `200 JSONResponse` (`ACCEPTED` or `DUPLICATE_ACCEPTED`).

3. **`POST /api/v1/channels/meta-whatsapp/status`** (`src/gateway/routes/status.py:50`)
   - **No signature verification.** Parses JSON body (returns `200 {"status": "rejected"}` on malformed JSON).
   - Iterates `entry[].changes[].value.statuses[]` (or fallback single payload dict).
   - Calls `_append_status_transition()` → non-atomic `load_json` → append → `save_json` to `events/{YYYY}/{MM}/{DD}/{identifier}_status.json`.

4. **`GET /api/v1/health/live` & `GET /api/v1/health/ready`** (`src/gateway/routes/health.py`)
   - `/live`: returns `200 {"status": "ALIVE", "timestamp": ...}`.
   - `/ready`: calls `EventStore.is_healthy()` which **writes and reads** `health/readiness_probe.json` on the active backend (returns `200` even on local FS fallback!).

5. **`GET /audio/{filename}`, `GET /`, `GET /health`, `GET /favicon.ico`** (`src/app.py`)
   - `/audio/{filename}`: uses `os.path.basename(filename)` (blocks path traversal), serves from `Config.AUDIO_OUTPUT_DIR` — **disconnected** from `TTSAdapter`, which writes to Blob Storage `media/outbound/...` instead!
   - `/` & `/health`: static JSON metadata.

6. **Async Worker Processing (`WorkerPipeline.process_work_item`)** (`src/worker/pipeline.py:69`)
   - **NOTE: No production loop or entrypoint calls this method.** Only `ReconciliationJob` (which itself lacks `__main__`) and unit tests call it.
   - Stage 1: `GeminiIntelligenceAdapter.process_input()` (sync) → text via Gemini/heuristic; audio attempts `repository.load_bytes(media_ref)` or `fetch_and_store_media` (returns `b"dummy_audio_bytes"` for `meta://media/{id}`).
   - Stage 2: If `CLARIFICATION_NEEDED` or `missing_fields`, calls `LanguageEngine.render_clarification()` → skips Decision Engine → dispatches outbound.
   - Stage 3: `MarketSnapshotReader.get_latest_snapshot()` (60s in-memory TTL cache → `market/snapshots/{crop}/{variety}/{district}/latest.json` → `UNAVAILABLE` fallback).
   - Stage 4: `DecisionEngine().evaluate()` (pure, deterministic; defaults missing `variety` to `"Finger"` and `offered_price` to `1.0` in caller!).
   - Stage 5: `LanguageEngine.render_decision()` → `LanguageTemplateEngine` + optional `TTSAdapter` (`edge-tts` → `media/outbound/...` → SAS URL). Note: `source_disclosure` is **not** appended to `text_content` and **not** sent.
   - Stage 6: `MetaWhatsAppClient.send_message(to_phone=participant_ref, ...)` → **passes 16-char hex hash instead of phone number!**

7. **Scheduled Container Apps Jobs**
   - `python -m src.data.ingestion.runner` → **Exits 0 immediately (no `__main__`)**.
   - `python -m src.worker.jobs.reconciliation` → **Exits 0 immediately (no `__main__`)**.
   - `python -m src.worker.jobs.cleanup` → Runs `CleanupJob().run_cleanup()` (ignores `RETENTION_DAYS` env var).

8. **Operator CLI: `python -m src.tools.replay`** (`src/tools/replay.py`)
   - `--list-dlq`: scans `work/dead-letter/`.
   - `--replay-dlq <message_id>`: moves payload back to `inbox/{message_id}.json`, resets `attempt=1`, adds audit metadata, deletes DLQ blob.
   - `--replay-event <event_path>`: reconstructs inbox item from `events/...` (drops `conversation_id` and `correlation_id`).

### 4.2 Data Models & Virtual Storage Schema

All durable state is stored as JSON or binary blobs inside **one** container (`market` in Bicep & `BlobStorageRepository` default), using virtual path prefixes:

| Prefix Pattern | Producer | Consumer | Schema / Content |
|---|---|---|---|
| `events/{YYYY}/{MM}/{DD}/{message_id}.json` | `EventStore` | `EventReplayManager` | `EventEnvelope` JSON (wraps `CanonicalInboundMessage`). |
| `events/{YYYY}/{MM}/{DD}/{id}_status.json` | `routes/status.py` | Manual audit | `{identifier, provider, created_at, last_updated_at, current_status, transitions[]}`. |
| `inbox/{message_id}.json` | `EventStore`, `replay.py` | `WorkLeaseManager`, `ReconciliationJob` | Untyped dict work item (`message_id`, `event_id`, `status`, `enqueued_at`, `input`, `participant_ref`, `attempt`, ...). |
| `index/providers/{provider}/{provider_message_id}.json` | `EventStore` | `EventStore.check_duplicate` | `{provider, provider_message_id, message_id, event_id, status, received_at, event_path, inbox_path}`. |
| `work/active/{message_id}.json` | `WorkLeaseManager` | `CleanupJob` | `{message_id, lease_id, leased_at, expires_at, duration_seconds, payload}`. |
| `work/dead-letter/{message_id}.json` | `WorkLeaseManager` | `EventReplayManager` | `{message_id, lease_id, dead_lettered_at, error_reason, error_details, original_payload}`. |
| `media/inbound/{YYYY}/{MM}/{DD}/{message_id}.ogg` | `GeminiIntelligenceAdapter` | `GeminiIntelligenceAdapter`, `CleanupJob` | Raw audio bytes (binary / base64 in memory store). |
| `media/outbound/{YYYY}/{MM}/{DD}/{response_id}.mp3` | `TTSAdapter` | Meta Graph API (via SAS), `CleanupJob` | Synthesized MP3 bytes. |
| `market/raw/{source}/{YYYY}/{MM}/{DD}/{batch_id}.json` | `IngestionRunner` | Audit | Raw API response wrapper + `records[]`. |
| `market/quarantine/{batch_id}.json` | `IngestionRunner` | Manual audit | Anomalous records + failure reasons. |
| `market/curated/{commodity}/{state}/{district}/{YYYY}/{MM}.json` | `IngestionRunner` | (Nothing reads it!) | List of normalized observation dicts + `variety`. |
| `market/snapshots/{commodity}/{variety}/{district}/latest.json` | `SnapshotPublisher` | `MarketSnapshotReader` | `MarketDataSnapshot` JSON. |
| `market/snapshots/{commodity}/{variety}/{district}/snapshot_{ts}_{batch_id}.json` | `SnapshotPublisher` | Audit | Versioned immutable `MarketDataSnapshot`. |
| `health/readiness_probe.json` | `EventStore.is_healthy` | `EventStore.is_healthy` | `{"status": "OK", "checked_at": "..."}`. |

> **Container naming mismatch:** `environment.bicep` comment lists `market, media, events, work` containers, but only creates `market`. `BlobStorageRepository` defaults `container_name = "market"` and writes all 6 top-level prefixes inside `market`.

### 4.3 Environment Variable Reconciliation Matrix

| Env Var Read in Code | File(s) | Provided in `deploy/azure/*.yaml`? | Issue |
|---|---|---|---|
| `APP_ENV`, `FLASK_ENV` | `src/app.py:50` | ❌ (YAML sets `ENVIRONMENT=production`) | Mismatch; `FLASK_ENV` leftover. |
| `PORT` | `src/app.py:51` | ✅ `gateway.yaml` (`"8080"`) | OK. |
| `LOG_LEVEL` | `src/app.py:52` | ❌ (defaults `INFO`) | OK. |
| `AUDIO_OUTPUT_DIR` | `src/app.py:68,70` | ❌ (defaults `/tmp/output_audio` on POSIX) | Fails on `readOnlyRootFilesystem: true` unless `/tmp` emptyDir mounted. |
| `META_APP_SECRET` | `src/app.py:54`, `routes/meta.py:45,77` | ✅ `gateway.yaml` (KV ref) | Fallback `"test_meta_app_secret"` in `meta.py`! |
| `META_VERIFY_TOKEN` | `src/app.py:55`, `routes/meta.py:45` | ✅ `gateway.yaml` (KV ref) | Fallback to `META_APP_SECRET` or `"default_verify_token"`! |
| `META_WHATSAPP_PHONE_ID` | `channels/meta/client.py:40` | ❌ | Missing in `worker.yaml` & `reconciliation-job.yaml`; defaults `"mock_phone_number_id"`. |
| `META_ACCESS_TOKEN`, `META_WHATSAPP_TOKEN` | `channels/meta/client.py:41` | ✅ `worker.yaml`, `reconciliation-job.yaml` | Silent simulation mode if unset. |
| `AZURE_STORAGE_CONNECTION_STRING` | `data/storage/blob_repo.py:124` | ❌ (YAML sets `STORAGE_ACCOUNT_NAME`) | **Critical mismatch** — Azure SDK never activates! |
| `STORAGE_BASE_DIR` | `data/storage/blob_repo.py:123` | ❌ (defaults `{cwd}/.storage_data`) | Ephemeral / fails on read-only FS. |
| `GEMINI_API_KEY` | `intelligence/adapter.py:54` | ✅ `worker.yaml`, `reconciliation-job.yaml` | Silent heuristic fallback if unset. |
| `GEMINI_MODEL` | `intelligence/adapter.py:56` | ❌ (defaults `"gemini-3.5-flash-lite"`) | Unverified default model ID. |
| `DATA_GOV_API_KEY` | `data/ingestion/adapters.py:48` | ❌ (YAML sets `DATA_GOV_IN_API_KEY`) | **Critical mismatch** — live fetch disabled! |
| `AGMARKNET_ENDPOINT_URL` | `data/ingestion/adapters.py:116` | ❌ | Used only by stub `AgmarknetAdapter`. |
| `RETENTION_DAYS` | **Never read in `src/`!** | ✅ `cleanup-job.yaml` (`"30"`) | Ignored by `CleanupJob.main()`. |

### 4.4 External API Contracts

- **Meta WhatsApp Inbound Webhook:** Expects `object`, `entry[0].changes[0].value.messages[0]` with `from`, `id`, `type` (`text` | `audio`), `text.body` or `audio.{id, mime_type}`; verified by `X-Hub-Signature-256: sha256=<hex>`. Status callbacks expect `entry[].changes[].value.statuses[]` with `{id, status, timestamp, recipient_id, errors}`.
- **Meta Graph API Outbound:** `POST https://graph.facebook.com/{graph_version}/{phone_number_id}/messages` with `Bearer` token and custom `X-Idempotency-Key` header (note: Meta Graph API does not natively honor `X-Idempotency-Key` for deduplicating outbound messages). Supports `text`, `audio` (`audio.link`), and `template` (`name="price_result_ta"`, `language.code="ta"`).
- **`data.gov.in` API:** `GET https://api.data.gov.in/resource/35985678-0d79-46b4-9ed6-6f13308a1d24` with `api-key`, `format=json`, `limit`, `offset`, `filters[State]`, `filters[District]`, `filters[Commodity]`, `sort[Arrival_Date]=desc`. Expects `{records: [{State, District, Market, Commodity, Variety, Grade, Arrival_Date, Min_Price, Max_Price, Modal_Price}]}`.
- **Google Gemini:** `genai.Client(api_key=...).models.generate_content(model=..., contents=..., config=GenerateContentConfig(system_instruction=..., response_mime_type="application/json", temperature=0.1))`.
- **Edge TTS:** `edge_tts.Communicate(text=..., voice="ta-IN-ValluvarNeural" | "en-IN-PrabhatNeural").stream()`.

---

## 5. Production-Grade Engineering Audit

### 5.1 SOLID & Design Principles

| Principle | Violation | Evidence (File & Symbol) | Why It Matters |
|---|---|---|---|
| **SRP** | God repository class mixes path naming, Azure SDK, local filesystem, in-memory test double, base64 encoding, and SAS URL generation. | `src/data/storage/blob_repo.py` (`BlobStorageRepository`, 334 L) | Any backend change (e.g., Managed Identity, async SDK, S3/GCS) risks breaking every layer and test double. |
| **SRP** | `IngestionRunner.run_ingestion` (165 L) handles fetching, raw archiving, fingerprinting, variety normalization, quarantine, monthly merge, and snapshot publishing in one method. | `src/data/ingestion/runner.py:36-205` | Hard to retry individual stages, test independently, or fix the curated-history snapshot bug cleanly. |
| **SRP** | `DecisionEngine.evaluate` (270 L) combines evidence gating, policy classification, offer/evidence scoring, confidence capping, risk grading, and legacy payload formatting. | `src/decision_engine/engine.py:55-327` | Policy changes touch unrelated scoring/risk code. |
| **SRP** | `src/app.py` combines env config, logging setup, FastAPI app factory, static file serving, and health routes. | `src/app.py` | Prevents clean app-factory testing and forces import-time side effects. |
| **OCP** | Hardcoded crop/variety synonyms, Tamil/English templates, and voice map inside class dicts and `if/elif` chains. | `normalizer.py:19`, `validator.py:14`, `templates.py`, `tts.py:21`, `meta.py:135` | Adding a second crop, district, or language (as promised in `PROPOSAL.md`) requires editing 5+ core source files. |
| **OCP** | `WorkerPipeline.process_work_item` hardcodes `DecisionEngine()` and `policy_version="1.0.0"`. | `src/worker/pipeline.py:149-152` | Cannot inject strategy/policy versions for A/B testing or shadow evaluation. |
| **LSP** | `ConfidenceStr` subclasses `str` with custom `__getitem__` returning non-char objects for `"value"`, `"band"`, `"caps_applied"`, and `dict.get()` semantics. | `src/contracts/v1/decision.py:100-130` | Breaks `str` substitutability (e.g. JSON serialization, slicing/indexing contracts, type checkers). |
| **ISP** | `BlobStorageRepository` forces read-only consumers (`MarketSnapshotReader`), event writers (`EventStore`), and binary media handlers (`TTSAdapter`) to depend on the same bloated 9-method interface including `clear()` and `generate_sas_url()`. | `src/data/storage/blob_repo.py` | Should be split into focused protocols (`ObjectStore`, `BlobReader`, `MediaUrlSigner`, `EventLog`). |
| **DIP** | Zero abstract storage protocol; high-level orchestrators (`WorkerPipeline`, `EventStore`, `WorkLeaseManager`, `LanguageEngine`, `ReconciliationJob`, `CleanupJob`, `EventReplayManager`) depend directly on concrete `BlobStorageRepository` and concrete adapters (`GeminiIntelligenceAdapter`, `MetaWhatsAppClient`). | Multiple modules under `src/` | Blocks clean swap to Azure Managed Identity, Azure Queue/Service Bus, Postgres, or fake test doubles without subclassing/mocking. |

### 5.2 Pythonic Code & Maintainability

- **Type annotations:** Good baseline coverage on function signatures, but heavily weakened by `Dict[str, Any]` for work items, delivery results, raw records, and `confidence: Any` on `DecisionOutput`. Untyped work-item dicts caused the `participant_ref` hash bug and missing `conversation_id` in `replay.py` to slip past review.
- **Exception handling & silent swallows:**
  - `src/intelligence/adapter.py:122`: `except Exception: pass` silently drops malformed Gemini JSON.
  - `src/intelligence/adapter.py:124`: catches broad `Exception` and silently falls back to regex heuristics, hiding 401/429 outages.
  - `src/platform/storage/event_store.py:41,95`: broad `except Exception: pass` on timestamp parsing and event validation.
  - `src/channels/meta/client.py:78,135`: broad `except Exception` defaults 24h window check to `True` (fail-open) and swallows JSON parse errors on 4xx bodies.
  - `src/data/storage/blob_repo.py:134,136,195,211,291,322`: broad catches hide Azure errors behind local FS fallback, `False`, `[]`, or fake SAS URLs.
  - `src/decision_engine/engine.py:61`: raises `DecisionEngineError` on `value <= 0`, unreachable via `Money` validator (redundant).
- **Logging bugs & leftover debug instrumentation:**
  - **Active bug in `src/app.py:83-94`:** `logging.basicConfig(format="... [ReqID: %(request_id)s] ...")` sets a root format requiring `request_id`, while `RequestIdFilter` is attached **only** to `logger = logging.getLogger("Ermozhi-Gateway")`. Any log emitted by `MetaWhatsAppGateway`, `EventStore`, `DeliveryStatusWebhook`, or `uvicorn` without `extra={"request_id": ...}` triggers a logging formatting error (`ValueError: Formatting field not found in record: 'request_id'`)!
  - Leftover `logger.warning(...)` debug traces in `src/gateway/routes/meta.py` (lines 72–76, 81, 88, 160, 164, 167), `src/worker/lease_manager.py` (41, 56), `src/worker/jobs/reconciliation.py` (34), and `src/intelligence/adapter.py` (104, 114, 141, 151).
  - `print()` calls in `src/tools/replay.py` (6 lines) and `src/worker/jobs/cleanup.py` (1 line).
- **Code duplication:**
  - `VARIETY_SYNONYMS` (`normalizer.py:19-35`) duplicates and **diverges** from `VARIETY_MAP` (`validator.py:14-35`, which adds `"நாட்டு"`, `"nattu"`, `"முட்டை"`).
  - `ALLOWED_AUDIO_MIME_TYPES` in `src/app.py:57-64` duplicates and **diverges** from `sanitizer.py:27-35` (`app.py` has `opus`/`mp3`/`m4a`; `sanitizer.py` has `mp4`/`wav`/`aac`/`x-wav`).
  - `_get_date_tuple()` + path string `events/{yyyy}/{mm}/{dd}/{id}_status.json` in `status.py:19-35` duplicates `BlobPathBuilder.event_status_path()`.
  - `SELL_THRESHOLD = 0.90` & `SELL_THRESHOLD_RATIO = 0.90` (same for `NEGOTIATE_THRESHOLD`) in `decision_engine/engine.py:46-49`.
  - `_date_partition` / date splitting logic repeated 4 times in `BlobPathBuilder` and once in `EventStore`.
- **Dead code & subtle logic bugs:**
  - `src/intelligence/validator.py:106-109`: `if raw_intent == "GENERAL_INQUIRY": intent = PRICE_EVALUATION else: intent = PRICE_EVALUATION` — dead branch, silently erases `ExtractionIntent.UNSUPPORTED`.
  - `src/decision_engine/engine.py:171`: `HOLD` branch appends `ReasonCode.OFFER_BELOW_REFERENCE` instead of `ReasonCode.OFFER_MATERIALLY_LOW` (enum member never used).
  - `src/decision_engine/engine.py:218`: `c_comp` false branch is dead code (already gated at line 80).
  - `src/decision_engine/engine.py`: never converts `Money.unit` (`kg`, `bag`, `tonne`) to `quintal` before dividing by median quintal price.
  - `src/language/templates.py:30-32`: reads `crop`/`variety`/`district` from `explanation.facts` (never set by `DecisionEngine.evaluate`) instead of `decision.evidence`.
  - `src/channels/meta/client.py:154,159`: `media_type` and `correlation_id` parameters are unused.
  - `TODO`/`FIXME`/`HACK`/`XXX`: **0** explicit markers found across `src/` and `tests/` (though several stubs/debug logs exist without markers).
  - **Unused imports:** `app.py` (`uuid`, `Optional`, `Request`, duplicate `Response`), `health.py` (`BaseModel`), `meta.py` (`ProcessingStatus`), `status.py` (`Response`, `Optional`, `List`, `BlobPathBuilder`), `rate_limit.py` (`Request`), `signature.py` (`base64`, `Dict`, `Any`), `validator.py` (`MarketRecordNormalizer`), `adapter.py` (`io`, `Dict`, `Any`, `ExtractionIntent`), `templates.py` (`Optional`, `Dict`, `Any`, `ExtractionIntent`, `IntelligenceOutput`), `tts.py` (`os`, `uuid`), `engine.py` (`Tuple`), `event_store.py` (`os`, `List`, `StorageError`), `masking.py` (`List`, `Union`), `tracer.py` (`Any`, `mask_sensitive_payload`), `runner.py` (`os`, `MarketDataSnapshot`), `client.py` (`time`), `pipeline.py` (`Tuple`, `MarketDataSnapshot`), `reconciliation.py` (`time`, `List`), `cleanup.py` (`os`, `time`, `List`), `replay.py` (`sys`, `json`).
- **Config fragmentation:** `os.getenv` / `os.environ` is scattered across 6 modules (`app.py`, `meta.py`, `client.py`, `adapters.py`, `blob_repo.py`, `intelligence/adapter.py`) with no `pydantic-settings` schema.

### 5.3 Data Structures, Algorithms & Performance

- **Blocking synchronous I/O inside `async def` event loops:**
  - `routes/meta.py` & `routes/health.py` & `routes/status.py` call synchronous `BlobStorageRepository` (disk/Azure SDK network I/O) directly inside `async def` endpoints, stalling Uvicorn's single event loop under concurrency.
  - `worker/pipeline.py` calls sync `GeminiIntelligenceAdapter.process_input()` (`requests.get` + `google-genai` HTTP call) and sync `MarketSnapshotReader` / `TTSAdapter.save_bytes` directly inside `async def`.
  - `security/sanitizer.py:124` calls blocking `socket.getaddrinfo()`.
- **Unbounded in-memory caches / dictionaries:**
  - `RateLimiter._windows` (`rate_limit.py:17`): never prunes inactive sender keys → linear memory leak over time.
  - `MarketSnapshotReader._cache` (`reader.py:27`): no max capacity, no thread lock, no negative caching.
- **Connection pool waste:**
  - `MetaWhatsAppClient.send_message` creates and destroys a new `httpx.AsyncClient()` on every message when `http_client` is not injected.
  - Gateway FastAPI `Depends()` factories instantiate a fresh `EventStore()`/`BlobStorageRepository()` per request.
- **Algorithmic / correctness issues:**
  - `IngestionRunner.run_ingestion` (`runner.py:176-182`) builds snapshots from **only** the current batch's `valid_observations` instead of loading `market/curated/...`, causing `distinct_date_count` to collapse on incremental daily fetches.
  - `IngestionRunner` deduplicates the current batch with `generate_fingerprint` (includes `grade`, excludes `modal_price`), then merges into `curated` with a *different* key (`source:date:market:variety:modal_price`, excludes `grade`!) — price corrections create duplicates.
  - `MarketRecordNormalizer.normalize_variety` and `DeterministicValidator.normalize_variety` use O(V) substring check `if synonym in clean or clean in synonym:` — single-char or short strings falsely match `"local"`/`"salem"`/`"bulb"`!
  - `SnapshotPublisher.build_snapshot` computes `age_days = (ref_date - latest_date).days` without checking negative age (future dates pass freshness).
  - `WorkLeaseManager.scan_inbox` calls `list_blobs("inbox/")` with no FIFO ordering, and on local FS `list_blobs` uses `os.walk` returning `[]` if prefix is a partial filename rather than a directory.
  - `BlobStorageRepository.save_bytes` base64-encodes bytes into `Dict[str, str]` in memory mode (+33% memory overhead for no reason).
  - `TTSAdapter.synthesize_to_storage` estimates MP3 duration as `len(bytes) / 16000` (128kbps), whereas Edge TTS outputs ~48kbps (~6000 B/s), underreporting duration by ~2.6×.
  - `normalizer.py:118` & `validator.py:77` use `or` chaining for numeric fields (`raw.get("modal_price") or ...`), so a legitimate `0` falls through to the next key; `normalize_record` also never rejects `NaN`/`Inf` (`float("nan") <= 0` is `False`) or `min_price > modal_price`.
  - `validator.py:57` strips all non-`[\d.]` chars (`"100-200"` → `100200.0`, `"14.500.00"` → `ValueError`).
  - `EventStore.is_healthy()` writes a shared blob on every readiness probe call (write amplification & lock contention under multiple replicas).

### 5.4 Security & Reliability Audit

| Severity | Finding | Location | Impact |
|---|---|---|---|
| **CRITICAL** | Default fallback secret `"test_meta_app_secret"` bypasses fail-closed signature check. | `src/gateway/routes/meta.py:77` | Anyone knowing the public repo default can forge valid HMAC-SHA256 webhooks if `META_APP_SECRET` is unset. |
| **CRITICAL** | `META_VERIFY_TOKEN` falls back to `META_APP_SECRET` or `"default_verify_token"`, checked with `==` (timing attack). | `src/gateway/routes/meta.py:45-47` | Weakens handshake and risks exposing/reusing app secret as verify token. |
| **CRITICAL** | Delivery status endpoint has **no HMAC verification** and interpolates untrusted `identifier` directly into blob path. | `src/gateway/routes/status.py:34,50` | Arbitrary spoofed delivery statuses + **path traversal** on local filesystem backend. |
| **CRITICAL** | Hashed `participant_ref` sent as WhatsApp `to_phone`; real phone discarded at ingress. | `src/gateway/routes/meta.py:130`, `src/worker/pipeline.py:58` | 100% outbound delivery failure in production (plus hardcoded dummy fallback `+919876543210`). |
| **HIGH** | `BlobStorageRepository` local FS backend lacks path-traversal check (`os.path.join(base_dir, blob_path)`). | `src/data/storage/blob_repo.py:157,183,245,269,296` | Paired with unvalidated `provider_message_id` or `status.py` `identifier`, enables arbitrary read/write/delete outside `.storage_data/`. |
| **HIGH** | Debug `logger.warning` logs raw webhook body (farmer phone numbers & message text) and signature header; `MetaWhatsAppClient` logs `to_clean`; `PIIMaskingFilter` never wired. | `routes/meta.py:72-81`, `channels/meta/client.py:172`, `platform/telemetry/masking.py` | Direct PII/secret leakage to Log Analytics / App Insights. Also `PIIMaskingFilter` doesn't redact `SECRET_KEYS` in `record.msg`. |
| **HIGH** | `Dockerfile` executes `COPY .env* ./` while `.dockerignore` only ignores `.env` (not `.env.production` / `.env.local`). | `Dockerfile:23`, `.dockerignore:8` | Risk of baking secrets into container image layers. |
| **HIGH** | SSRF (`validate_media_url`) and MIME/size (`validate_media_payload`) guards are completely unwired from `GeminiIntelligenceAdapter.fetch_and_store_media`. | `src/intelligence/adapter.py:80`, `src/gateway/security/sanitizer.py` | Unrestricted server-side GET + unbounded memory buffering (`resp.content`). Note: DNS check before `requests.get` is also vulnerable to DNS rebinding (TOCTOU). |
| **HIGH** | Non-atomic 3-blob commit & check-then-act race in `EventStore.persist_inbound_message`. | `src/platform/storage/event_store.py:80-163` | Duplicate concurrent webhooks race past `check_duplicate`; partial write failure leaves orphan inbox items without dedup index. |
| **HIGH** | In-memory-only leases in `WorkLeaseManager`; no Azure Blob Lease / ETag; no `lease_id` check on `complete`/`dead_letter`. | `src/worker/lease_manager.py:34,151,167` | Multi-replica workers double-process messages and can delete another worker's active lease. |
| **MEDIUM** | Silent mock/simulation fallbacks (`BlobStorageRepository` FS fallback + mock SAS URL, `MetaWhatsAppClient` `"ACCEPTED"` simulation mode, `pipeline.py` `offered_price or 1.0`, `variety or "Finger"`). | `blob_repo.py`, `client.py`, `pipeline.py` | Masks misconfigurations in production as apparent successes. |
| **MEDIUM** | Missing timeout/retry on Gemini SDK calls; missing jitter in `MetaWhatsAppClient._post_with_retry` despite docstring; `float(Retry-After)` crashes on HTTP-date header; `is_within_24h_window` fails open on parse error. | `adapter.py:107,149`, `client.py:78,109-125` | Hangs, thundering herd retries, or policy violations. |
| **MEDIUM** | `IngestionRunner` overwrites existing valid snapshot with `UNAVAILABLE` when adapter fetch fails (catches exception, sets `records = []`). | `src/data/ingestion/runner.py:64-67,183-193` | Transient `data.gov.in` outage wipes out live price reference data! |
| **MEDIUM** | `IngestionRunner` & `ReconciliationJob` have no `__main__`; `worker.yaml` has no `command`; `readOnlyRootFilesystem: true` lacks writable `/tmp` emptyDir mount for `AUDIO_OUTPUT_DIR`. | `deploy/azure/*.yaml`, `runner.py`, `reconciliation.py` | Deployed containers either run the wrong process, exit without doing work, or fail on boot. |
| **LOW** | `Dockerfile` runs as `root` (no `USER`), uses `uvicorn` instead of `gunicorn` workers, has no `HEALTHCHECK`, and ignores `PORT` in `EXPOSE`. | `Dockerfile` | Suboptimal container hardening. |
| **LOW** | `EventStore` / `status.py` / `IngestionRunner` perform non-atomic read-modify-write on JSON blobs without ETags. | `status.py:37-48`, `runner.py:157-169`, `reconciliation.py:107` | Concurrent updates silently overwrite each other. |

### 5.5 Version Upgradeability & Open-Source Readiness

- **Dependency management (`requirements.txt`):**
  - All 11 packages use open-ended lower bounds (`>=`), **no upper bounds**, **no lockfile** (`uv.lock`, `poetry.lock`, `pip-compile`), and **no `pyproject.toml`**.
  - **Missing runtime deps:** `azure-storage-blob`, `azure-identity` (required for Azure Blob + Managed Identity).
  - **Missing dev/test deps:** `pytest`, `pyyaml` (required by `tests/platform/test_deployment_validation.py`).
  - **Unused declared deps:** `pandas>=2.2.0`, `gTTS>=2.5.1`, `gunicorn>=21.2.0`, `python-multipart>=0.0.9`.
- **Potentially outdated / unverified external APIs & models:**
  - `MetaWhatsAppClient` defaults to Graph API **`v19.0`** (released Jan 2024; nearing/past Meta's ~2-year deprecation lifecycle).
  - `GeminiIntelligenceAdapter` defaults to **`gemini-3.5-flash-lite`** — verify availability in the target Google GenAI API version before deploying.
- **Test suite coverage & blind spots:**
  - Static count: **18 test files, 118 `test_*` functions, 4 `@pytest.mark.parametrize` blocks** (2,662 lines of tests vs. 5,158 lines of `src/`). Prior run noted in `PRODUCTION_RCA_REPORT.md`: `158 passed, 1 warning`.
  - **False-confidence blind spots** (tests pass while real E2E flow is broken):
    - `test_language_tts.py` injects `facts={"crop": ..., "variety": ..., "district": ...}` manually, hiding the `templates.py` vs `DecisionEngine` mismatch.
    - `test_reconciliation_job.py` & `test_replay_tool.py` pass raw phone numbers in `participant_ref`, hiding `meta.py`'s SHA-256 hashing bug.
    - `test_intelligence_adapter.py` mocks `requests.get("https://lookaside.fbsbx.com/...")`, hiding `meta://media/{id}` → `b"dummy_audio_bytes"`.
    - `test_status_callbacks.py` calls `/status` with no signature header.
    - `test_deployment_validation.py` never checks `worker.yaml` `command`, env var name parity, or `bicep` container coverage.
    - `test_meta_webhook.py` never tests missing `META_APP_SECRET` / `META_VERIFY_TOKEN` fail-closed behavior.
    - Zero integration tests chaining `meta.py` → `EventStore` → `WorkerPipeline` → `MetaWhatsAppClient`.
    - `tests/fixtures/*.json` are unused by any test.
- **Linting, formatting, typing, CI/CD:**
  - **None configured:** no `ruff`, `flake8`, `black`, `isort`, `mypy`, `pyright`, `pre-commit`, or `bandit`/`pip-audit`.
  - `.github/workflows/publish-image.yml` only builds/pushes Docker image with hardcoded tag `:v1.0.0` (no tests, no lint, no commit-SHA tag, no ACR target matching ACA YAML). Duplicate stale copy lives in `.github/ISSUE_TEMPLATE/workflows/publish-image.yml`.
- **Open-source readiness:**
  - `LICENSE` (MIT) is present ✅, `.gitignore` is clean ✅, issue templates exist ✅.
  - Missing `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `SECURITY.md`, `CHANGELOG.md`, `.env.example` (referenced in `docs/README.md` and `.gitignore` but **absent from repo!**), and `pyproject.toml`.
  - `README.md` is truncated mid-Quick-Start, has placeholder links (`your-demo-link.com`, `your-org/your-repo`), and inconsistent SDG badge (`Goal 3` vs `Goals 2 & 8`). `docs/images/banner.png` is 6.2 MB (bloats repo clone size).
  - Historical branding inconsistent across repo: `Ermozhi`, `Ulavan Connect`, `AI Fortune`, `hunger-team-382-ai-fortune`.

---

## 6. Leaf-Node Learning Path

Follow this bottom-up/entry-to-leaf reading order (~2.5 hours total) to master the entire codebase cleanly:

1. **Entry & Config Shell**
   - [src/app.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/app.py) — FastAPI setup, `Config`, logging bug, `/audio` & `/health`, router wiring.
   - [Dockerfile](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/Dockerfile) & [requirements.txt](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/requirements.txt) — Runtime image and dependency gaps.
2. **Canonical Data Contracts (Read First Among `src/` Packages)**
   - [src/contracts/v1/events.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/contracts/v1/events.py) — `CanonicalInboundMessage`, `EventEnvelope`, `ProcessingStatus`.
   - [src/contracts/v1/intelligence.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/contracts/v1/intelligence.py) — Fail-closed Pydantic `@model_validator` pattern.
   - [src/contracts/v1/market.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/contracts/v1/market.py) — `MarketObservation` & `MarketDataSnapshot`.
   - [src/contracts/v1/decision.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/contracts/v1/decision.py) — `Money`, `DecisionInput`, `DecisionOutput`, `ConfidenceStr` hack.
   - [src/contracts/v1/language.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/contracts/v1/language.py) — `LanguageInput`/`LanguageOutput`, `FallbackStatus`.
3. **Storage & Platform Primitives (Leaf Infrastructure)**
   - [src/data/storage/blob_repo.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/data/storage/blob_repo.py) — `BlobPathBuilder` & multi-backend `BlobStorageRepository`.
   - [src/platform/storage/event_store.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/platform/storage/event_store.py) — 3-blob persistence, dedup index, health probe.
   - [src/platform/telemetry/masking.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/platform/telemetry/masking.py) & [tracer.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/platform/telemetry/tracer.py) — Unwired `PIIMaskingFilter` & `ContextVar` tracing.
4. **Ingress Gateway Layer**
   - [src/gateway/security/signature.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/gateway/security/signature.py) & [sanitizer.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/gateway/security/sanitizer.py) — HMAC-SHA256 & unwired SSRF/MIME validators.
   - [src/gateway/middleware/rate_limit.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/gateway/middleware/rate_limit.py) — Sliding-window rate limiter.
   - [src/gateway/routes/health.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/gateway/routes/health.py), [meta.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/gateway/routes/meta.py), [status.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/gateway/routes/status.py) — Full HTTP ingress surface.
5. **Market Data Pipeline (Producer → Reader)**
   - [src/data/ingestion/adapters.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/data/ingestion/adapters.py) — `DataGovInAdapter` & stub `AgmarknetAdapter`.
   - [src/data/ingestion/normalizer.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/data/ingestion/normalizer.py) — Variety synonyms, date parsing, fingerprinting.
   - [src/data/snapshots/publisher.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/data/snapshots/publisher.py) — Median/CV/trend math & freshness SLA.
   - [src/data/ingestion/runner.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/data/ingestion/runner.py) — Batch ingestion orchestration.
   - [src/data/reader.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/data/reader.py) — TTL-cached read-only accessor.
6. **Core Domain Pipeline (Intelligence → Decision → Language → Channel)**
   - [src/intelligence/validator.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/intelligence/validator.py) & [adapter.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/intelligence/adapter.py) — Deterministic validation & Gemini multimodal adapter.
   - [src/decision_engine/engine.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/decision_engine/engine.py) — Heart of domain logic (pure deterministic scoring & gating).
   - [src/language/templates.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/language/templates.py), [tts.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/language/tts.py), [engine.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/language/engine.py) — Zero-hallucination localization & streaming Edge TTS.
   - [src/channels/meta/client.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/channels/meta/client.py) — Meta Cloud API outbound delivery.
7. **Worker Orchestration, Jobs & Ops CLI**
   - [src/worker/lease_manager.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/worker/lease_manager.py) — Inbox scan & lease lifecycle.
   - [src/worker/pipeline.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/worker/pipeline.py) — Ties all 6 stages together.
   - [src/worker/jobs/reconciliation.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/worker/jobs/reconciliation.py) & [cleanup.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/worker/jobs/cleanup.py) — Recovery & retention jobs.
   - [src/tools/replay.py](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/src/tools/replay.py) — Manual DLQ & event replay CLI.
8. **Cloud Topology & Context Docs**
   - [deploy/azure/environment.bicep](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/deploy/azure/environment.bicep), [gateway.yaml](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/deploy/azure/gateway.yaml), [worker.yaml](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/deploy/azure/worker.yaml), `deploy/azure/jobs/*.yaml`.
   - [PRODUCTION_RCA_REPORT.md](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/PRODUCTION_RCA_REPORT.md) — Historical production failure context.
   - [overView/PRODUCTION_ARCHITECTURE_REDESIGN.md](file:///f:/Program%20Files/vs%20code/Decillium_farmerProduct/overView/PRODUCTION_ARCHITECTURE_REDESIGN.md) — Intended target architecture (compare against reality!).

---

## 7. Critical Gaps & Open Questions (Must Resolve Before Redesign)

1. **Storage & Queue Architecture Decision:** Keep Azure Blob Storage as event store + inbox queue (with `azure-identity` Managed Identity, real Blob Leases + ETags, and no FS fallback), **or** introduce a proper queue (Azure Storage Queues / Service Bus) and relational DB (Postgres) for idempotency, locking, status transitions, and multi-replica safety?
2. **Container Layout:** Single `market` container with prefixes (`events/`, `inbox/`, `index/`, `work/`, `media/`) vs. separate containers matching `environment.bicep` comments?
3. **Worker Execution Model:** Dedicated long-running ACA worker process (`minReplicas >= 1` or KEDA queue scaler) vs. event-driven ACA Job? (Current `minReplicas: 0` with no HTTP ingress and no KEDA rule means a blob-polling worker will never wake up!)
4. **Recipient Phone Number Storage & Privacy:** How should the farmer's real WhatsApp phone number be stored so the worker can reply while protecting PII (e.g., encrypted field in `inbox/` / Key Vault-backed envelope encryption, vs. separate vault mapping keyed by `participant_ref`)?
5. **WhatsApp Audio Download Flow:** Implement real two-step Meta Graph API media fetch (`GET /{media_id}` → validate returned URL with `validate_media_url` + `validate_media_payload` → download with Bearer token → stream to Blob) — and remove the `b"dummy_audio_bytes"` stub.
6. **Canonical Policy Thresholds:** Which thresholds are authoritative for Erode turmeric — **70% / 78%** (`PROPOSAL.md`, `docs/README.md`) or **80% / 90%** (`DecisionEngine`)? Should `OFFER_MATERIALLY_LOW` be emitted for `HOLD`? How should `kg` / `bag` / `tonne` offers be converted to `quintal` (e.g., what standard bag weight: 50kg, 65kg, 70kg)?
7. **Market Snapshot Windowing Strategy:** Should `IngestionRunner` merge `market/curated/` rolling history (e.g., last 7–14 days) before calling `SnapshotPublisher.build_snapshot()`, and how should it behave on `data.gov.in` transient failure (preserve last-good snapshot instead of overwriting with `UNAVAILABLE`)?
8. **AI Model & Provider Contract:** Confirm the exact production Gemini model ID (replace unverified `gemini-3.5-flash-lite` default), decide whether heuristic regex fallback is desirable in production or should fail closed to `CLARIFICATION_NEEDED`, and define latency/timeout/retry budgets.
9. **Voice Strategy & Public Media Hosting:** Deliver outbound MP3s via Azure Blob SAS URLs (requires `generate_blob_sas` with User Delegation Key under Managed Identity — `account_key` does NOT exist when using Managed Identity!), or upload media directly to Meta Media API (`POST /{phone_number_id}/media`), eliminating public SAS URLs altogether?
10. **Multi-Turn Clarification State & Conversation Context:** When the bot asks *"Virali or Kizhangu?"*, there is currently **zero session/conversation state** to link the farmer's follow-up reply (`"Virali"`) with the previous message's offered price (`"₹14,000"`). Is multi-turn state required for v1 production?
11. **Branding, Governance & Repo Hygiene:** Standardize project name (`Ermozhi` vs `Ulavan Connect`), fix `README.md`, add `.env.example` & `pyproject.toml`, remove misplaced `.github/ISSUE_TEMPLATE/workflows/publish-image.yml`, shrink 6.2 MB `banner.png`, align CI/CD target registry (GHCR vs ACR), and add automated pytest/lint/typecheck gates before re-enabling deploys.
12. **Domain Expansion Scope:** Should v1 stay strictly Erode/Turmeric with config-driven registries (`crops.yaml` / `locales/`), or generalize immediately to multiple crops, districts, and languages?

---

*End of report. Generated via read-only inspection of `Decillium_farmerProduct`.*
