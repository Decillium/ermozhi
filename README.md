<div align="center">

  <img src="docs/images/banner.png" alt="Ermozhi Banner" width="100%">

  # Ermozhi v2

  **Tamil-first WhatsApp market price verification assistant for smallholder turmeric farmers in Erode, Tamil Nadu.**

  [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
  [![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB.svg)](pyproject.toml)
  [![Azure Container Apps](https://img.shields.io/badge/Azure-Container%20Apps%20%2B%20KEDA-0078D4.svg)](deploy/azure/environment.bicep)

  [Architecture Blueprint](ARCHITECTURE_BLUEPRINT_V2.md) · [Operations Runbook](docs/operations/DEPLOYMENT_AND_REPLAY.md) · [Security Policy](SECURITY.md) · [Contributing](CONTRIBUTING.md)

</div>

---

## Problem Statement

Erode, India's leading turmeric hub, cultivates nearly 14,500 hectares of turmeric—contributing 24% of Tamil Nadu's cultivation area and over 33% of the state's production. Over 80% of holdings are small and marginal farms (< 2 hectares). During harvest season, farmers must decide whether to accept a trader's offer for **Finger (Virali)** or **Bulb (Kizhangu)** turmeric without fast access to verified AGMARKNET mandi prices. A gap of ₹800–₹1,200 per quintal across a typical 10–30 quintal harvest directly erodes seasonal income.

## What Ermozhi v2 Does

Farmers send a **Tamil/Tanglish/English text message or voice note** on WhatsApp quoting a trader's offer (for example, `₹140/kg விரலி` or `9100 மூட்டை கிழங்கு`). Ermozhi:

1. **Verifies & Protects Privacy at Ingress:** Fail-closed Meta HMAC-SHA256 webhook verification, Stage 1A deterministic security gate, keyed HMAC-SHA256 `participant_ref` hashing, and **AES-256-GCM** encryption of ephemeral Meta BSUID / E.164 phone targets (never stored in cleartext in logs, audit blobs, or tables).
2. **Handles Multi-Turn Clarification:** Persists partial drafts in Azure Table Storage with a **15-minute TTL** and ETag optimistic concurrency so follow-up replies (e.g., `"Virali"`) merge cleanly into the open quote.
3. **Evaluates Deterministically via Externalized Policy:** Converts units (`kg`, `bag` = 65 kg, `tonne`, Tamil aliases) into `quintal` using exact `Decimal` math and classifies the offer against verified AGMARKNET/data.gov.in rolling snapshots as **SELL** (`>= 90%`), **NEGOTIATE** (`80%–89.9%`), **HOLD** (`< 80%`), or **WAIT** (evidence-gate failure).
4. **Replies in Tamil (Text + Voice):** Renders evidence-bound Tamil/English templates with mandatory source disclosure and delivers outbound Edge TTS voice notes directly through the **Meta Media API** (no public Blob SAS URLs).

---

## Architecture (Azure for Students Near-\$0 Stack)

Ermozhi v2 uses a **single Azure Storage Account** (`Standard_LRS`, `StorageV2`, TLS 1.2, zero public blob access) authenticated exclusively via **Managed Identity** (`DefaultAzureCredential`)—no paid Postgres, no Service Bus, and no connection strings in production.

```mermaid
flowchart LR
    Farmer["Farmer (WhatsApp)"] <--> Meta["Meta Cloud API (v23.0)"]
    Meta -- "Signed POST /webhook & /status" --> GW["ermozhi-gateway (FastAPI, min=0)"]

    subgraph Sec["Stage 1A & Privacy"]
        Gate["Deterministic Gate (SAFE | MODERATE | HIGH_RISK)"]
        Crypto["HMAC-SHA256 Ref + AES-256-GCM Target Cipher"]
    end

    GW --> Gate --> Crypto

    subgraph Stg["Single Azure Storage Account (MI RBAC)"]
        Dedup["Table: InboundDedup"]
        Queue["Queues: inbound-work / inbound-dlq"]
        Sessions["Table: ClarificationSessions (15m TTL)"]
        Statuses["Table: DeliveryStatuses (append-only)"]
        Blobs["Blobs: market / audit"]
    end

    GW --> Dedup
    GW --> Queue
    GW --> Statuses
    GW --> Blobs

    Queue -- "KEDA scale-to-zero (queueLength=1)" --> Worker["ermozhi-worker (7-Stage Async Pipeline)"]
    Worker --> Sessions
    Worker --> Blobs
    Worker -- "2-step media fetch / Media API upload" --> Meta
    Worker -- "Stage 1B nonce-isolated JSON" --> Gemini["Gemini 2.5 Flash"]
    Worker -- "In-memory MP3" --> TTS["Edge TTS (ta-IN)"]

    Ingest["Job: market-ingestion (hourly)"] --> DataGov["data.gov.in / AGMARKNET"]
    Ingest --> Blobs
    Cleanup["Job: retention-cleanup (daily)"] --> Stg
    KV["Azure Key Vault (RBAC)"] -. "Secret refs" .-> GW
    KV -. "Secret refs" .-> Worker
```

### Cost-Control Guardrails
- **Scale-to-zero** (`minReplicas: 0`, `0.25` CPU / `0.5Gi`) for both `ermozhi-gateway` and `ermozhi-worker` (KEDA `azure-queue` scaler).
- **Single Storage Account** hosting Blob (`market`, `audit`), Queue (`inbound-work`, `inbound-dlq`), and Table (`InboundDedup`, `ClarificationSessions`, `DeliveryStatuses`).
- **Log Analytics capped** at `0.1 GB/day` with `30`-day retention in [`deploy/azure/environment.bicep`](deploy/azure/environment.bicep).
- **Zero-cost local dev & CI** via **Azurite** (`docker-compose.yml`).

---

## Tech Stack

| Layer | Technology |
|---|---|
| **Runtime** | Python 3.11+ (strict `mypy --strict`, `ruff`) |
| **Ingress / API** | FastAPI + Gunicorn/Uvicorn (pure async factory `src.app:create_app()`) |
| **Worker** | Async daemon (`python -m src.worker`) with visibility-timeout renewal heartbeat & graceful `SIGTERM` drain |
| **AI / Voice** | `google-genai` (`gemini-2.5-flash` structured JSON), `edge-tts` (in-memory MP3) |
| **Messaging** | Meta WhatsApp Cloud API (`v23.0`, BSUID & E.164 support, Media API upload) |
| **Storage & Auth** | Single Azure Storage Account (Blob, Queue, Table) via `azure-identity` Managed Identity |
| **Security** | HMAC-SHA256 webhooks & identity refs, AES-256-GCM envelope encryption w/ key rotation, Two-Stage prompt-injection defense |
| **IaC / CI** | Bicep + Azure Container Apps YAML, GitHub Actions (`uv`, `ruff`, `mypy`, `pytest`, Azurite) |

---

## Policy Customization (Zero Code Changes)

All thresholds, unit conversions, variety synonyms, session TTLs, and security limits live in [`config/policies/turmeric_erode_v1.yaml`](config/policies/turmeric_erode_v1.yaml), validated at load time by Pydantic v2 (`src/contracts/v1/policy.py`):

- **Action ratios:** `sell_ratio: "0.90"`, `negotiate_ratio: "0.80"`, `counter_target_ratio: "0.95"`
- **Units:** Canonical `quintal` (100 kg), converting `kg`, `kilogram`, `tonne`/`ton`, `bag` (65 kg), and Tamil aliases (`கிலோ`, `மூட்டை`, `க்விண்டால்`)
- **Evidence gate:** `freshness_sla_hours: 72`, `min_distinct_dates_fresh: 3`, `rolling_window_days: 14`
- **Session:** `clarification_ttl_minutes: 15`, `max_turns: 3`

To adjust pricing thresholds or add a synonym, edit the YAML file—no Python changes are required.

---

## Local Quickstart

### Prerequisites
- Python 3.11+ and [`uv`](https://docs.astral.sh/uv/)
- Docker (optional, for live Azurite integration tests)

### 1. Install Dependencies
```bash
uv sync --extra dev
```

### 2. Configure Local Environment
```bash
cp .env.example .env
```
Generate local cryptographic keys (base64-encoded 32-byte values):
```bash
python -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"
```
Set `PARTICIPANT_HMAC_KEY_B64` and `TARGET_ENCRYPTION_KEYS_JSON` (`{"k1":"<base64-key>"}`) in `.env`. Never commit `.env`.

### 3. Start Local Azurite Emulator
```bash
docker compose up -d azurite
```
Exposes Blob (`10000`), Queue (`10001`), and Table (`10002`) endpoints matching `.env.example`.

### 4. Run Services Locally
```bash
# Gateway (with auto-reload)
uv run uvicorn "src.app:create_app" --factory --reload --port 8080

# Worker daemon
uv run python -m src.worker

# One-shot market ingestion or retention cleanup
uv run python -m src.data.ingestion.runner
uv run python -m src.worker.jobs.cleanup
```

### 5. Run Verification Checks
```bash
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy --strict src tests
uv run pytest
```
Integration tests in [`tests/integration/test_azurite_storage.py`](tests/integration/test_azurite_storage.py) automatically run when Azurite is reachable and cleanly skip otherwise.

---

## Repository Layout

```text
config/policies/          # Versioned YAML policies (thresholds, units, synonyms)
src/
  contracts/v1/           # Canonical frozen Pydantic v2 schemas
  policy/                 # Policy loader & word-boundary Unicode taxonomy
  platform/
    ports.py              # Narrow typing.Protocol interfaces (DIP/ISP)
    security/             # AES-256-GCM cipher, HMAC identity, Stage 1A gate, sanitizer, signatures
    telemetry/            # Root-handler JSON logging, PII masking, correlation context
    azure_storage/        # Async Managed-Identity Blob, Queue & Table adapters
    memory_storage/       # Honest in-memory fakes for fast unit/E2E tests
  decision_engine/        # Pure zero-I/O deterministic pricing engine
  data/                   # Async data.gov.in adapter, normalizer, rolling snapshots, LRU reader
  intelligence/           # Nonce-isolated Stage 1B Gemini adapter & Decimal post-validator
  language/               # Evidence-bound Tamil/English templates & in-memory Edge TTS
  channels/meta/          # Meta WhatsApp v23.0 client (BSUID/E.164, 2-step media fetch, upload)
  gateway/                # Lifespan DI, correlation & 1MB body guard, webhook/status/health routes
  worker/                 # 7-stage pipeline, 15m session manager, daemon, cleanup job
  tools/replay.py         # Async operator CLI for inbound-dlq inspection & replay
deploy/azure/             # Bicep environment + ACA gateway/worker/job manifests
tests/
  unit/                   # Fast unit, contract, E2E & deploy-parity tests
  integration/            # Live Azurite storage contract suite
```

---

## Documentation

- [Architecture Blueprint v2](ARCHITECTURE_BLUEPRINT_V2.md) — HLD, LLD, security model, and migration slices
- [Deployment & Replay Runbook](docs/operations/DEPLOYMENT_AND_REPLAY.md) — Bicep provisioning, Managed Identity RBAC, Key Vault secret list, AES-256-GCM key rotation, and DLQ replay CLI
- [Contributing Guide](CONTRIBUTING.md)
- [Security Policy](SECURITY.md)
- [Code of Conduct](CODE_OF_CONDUCT.md)
- [Changelog](CHANGELOG.md)

## License

Licensed under the [MIT License](LICENSE). Copyright (c) 2026 GDG Coimbatore — Tech for Good 2026.
