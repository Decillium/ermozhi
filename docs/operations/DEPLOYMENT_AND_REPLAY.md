# Ermozhi v2 — Deployment, Security & Replay Runbook

## 1. Cloud Topology (Azure for Students Near-\$0)

Ermozhi v2 deploys into a single resource group (`centralindia`) backed by **one Azure Storage Account** (`Standard_LRS`, `StorageV2`, `allowBlobPublicAccess: false`, `TLS1_2`):

| Component | Manifest | Role |
|---|---|---|
| **Environment, Storage, Key Vault, Logs** | [`deploy/azure/environment.bicep`](../../deploy/azure/environment.bicep) | Provisions single Storage Account (containers: `market`, `audit`; queues: `inbound-work`, `inbound-dlq`; tables: `InboundDedup`, `ClarificationSessions`, `DeliveryStatuses`), RBAC Key Vault w/ purge protection, Log Analytics (`0.1 GB/day` cap, `30`-day retention), App Insights, and ACA Environment. |
| **`ermozhi-gateway`** | [`deploy/azure/gateway.yaml`](../../deploy/azure/gateway.yaml) | Public HTTPS FastAPI ingress (`minReplicas: 0`, `maxReplicas: 2`, `0.25` CPU / `0.5Gi`, `readOnlyRootFilesystem: true`). Runs fail-closed HMAC checks, Stage 1A security gate, AES-256-GCM target encryption, atomic dedup, queue handoff, and append-only `/status` callbacks. |
| **`ermozhi-worker`** | [`deploy/azure/worker.yaml`](../../deploy/azure/worker.yaml) | Private async worker (`command: ["python", "-m", "src.worker"]`, KEDA `azure-queue` scaler on `inbound-work`, `queueLength: "1"`, `minReplicas: 0`). Runs 7-stage pipeline, 15-min clarification sessions, Stage 1B Gemini, pure `DecisionEngine`, in-memory Edge TTS, and Meta Media API upload. |
| **`ermozhi-job-market-ingestion`** | [`deploy/azure/jobs/market-ingestion-job.yaml`](../../deploy/azure/jobs/market-ingestion-job.yaml) | Scheduled hourly `0 6-18/1 * * *` (`python -m src.data.ingestion.runner`). Merges rolling 14-day curated snapshots and preserves last-good `latest.json` on upstream outages. |
| **`ermozhi-job-retention-cleanup`** | [`deploy/azure/jobs/cleanup-job.yaml`](../../deploy/azure/jobs/cleanup-job.yaml) | Scheduled daily `0 2 * * *` (`python -m src.worker.jobs.cleanup`, `RETENTION_DAYS=30`). Purges expired `ClarificationSessions`, old `DeliveryStatuses`, old `inbound-dlq` entries, and old `market/raw/` + `market/quarantine/` blobs. |

> Note: The legacy `reconciliation-job.yaml` was removed in v2 because Azure Storage Queues provide native atomic dequeue, visibility-timeout leases, and `dequeue_count`-based poison-message routing.

---

## 2. Managed Identity RBAC Matrix

All Container Apps and Jobs use **System-Assigned Managed Identity** (`DefaultAzureCredential`). Zero storage connection strings or cloud keys are stored in environment variables.

| Principal | Storage Account Scope | Key Vault Scope |
|---|---|---|
| `ermozhi-gateway` | `Storage Blob Data Contributor`, `Storage Queue Data Contributor`, `Storage Table Data Contributor` | `Key Vault Secrets User` |
| `ermozhi-worker` | `Storage Blob Data Contributor`, `Storage Queue Data Contributor`, `Storage Table Data Contributor` | `Key Vault Secrets User` |
| `ermozhi-job-market-ingestion` | `Storage Blob Data Contributor` | `Key Vault Secrets User` |
| `ermozhi-job-retention-cleanup` | `Storage Blob Data Contributor`, `Storage Queue Data Contributor`, `Storage Table Data Contributor` | *(none required)* |

---

## 3. Required Azure Key Vault Secrets

Create these secrets in the provisioned Key Vault before starting the Container Apps (values must match `AppSettings` production fail-closed checks):

| Key Vault Secret Name | AppSettings Env Var | Used By | Format / Notes |
|---|---|---|---|
| `meta-app-secret` | `META_APP_SECRET` | Gateway | Meta App Secret for HMAC-SHA256 webhook verification |
| `meta-verify-token` | `META_VERIFY_TOKEN` | Gateway | Meta webhook `hub.verify_token` challenge secret |
| `meta-access-token` | `META_ACCESS_TOKEN` | Worker | Permanent/system-user Meta WhatsApp Graph API token |
| `meta-phone-number-id` | `META_PHONE_NUMBER_ID` | Worker | WhatsApp Business phone number ID |
| `gemini-api-key` | `GEMINI_API_KEY` | Worker | Google Gemini API key |
| `data-gov-in-api-key` | `DATA_GOV_IN_API_KEY` | Ingestion Job | `data.gov.in` AGMARKNET API key |
| `participant-hmac-key-b64` | `PARTICIPANT_HMAC_KEY_B64` | Gateway, Worker | Base64-encoded 32-byte key for `participant_ref` HMAC-SHA256 |
| `target-encryption-keys-json` | `TARGET_ENCRYPTION_KEYS_JSON` | Gateway, Worker | JSON keyring, e.g. `{"k1":"<b64-32-bytes>"}` |
| `active-encryption-key-id` | `ACTIVE_ENCRYPTION_KEY_ID` | Gateway, Worker | Active key ID in keyring (e.g. `k1`) |

Generate 32-byte base64 keys locally:
```bash
python -c "import os,base64; print(base64.b64encode(os.urandom(32)).decode())"
```

---

## 4. Deployment Steps

### Step 1: Provision Infrastructure via Bicep
```bash
az group create --name rg-ermozhi-prod --location centralindia

az deployment group create \
  --resource-group rg-ermozhi-prod \
  --template-file deploy/azure/environment.bicep \
  --parameters environmentName=prod
```
Capture outputs: `storageAccountName`, `keyVaultUri`, and `environmentId`.

### Step 2: Populate Key Vault Secrets & Assign RBAC
Grant your operator account `Key Vault Secrets Officer`, add the 9 secrets listed in Section 3, and export deployment variables (`SUBSCRIPTION_ID`, `RESOURCE_GROUP`, `ACA_ENVIRONMENT_NAME`, `KEY_VAULT_NAME`, `STORAGE_ACCOUNT_NAME`, `GHCR_OWNER`, `IMAGE_TAG` set to the verified commit SHA from `.github/workflows/publish-image.yml`).

### Step 3: Deploy Gateway, Worker, and Scheduled Jobs
Render the `${VAR}` placeholders in each YAML (e.g., via `envsubst`) before applying:
```bash
az containerapp create --resource-group rg-ermozhi-prod --yaml gateway.rendered.yaml
az containerapp create --resource-group rg-ermozhi-prod --yaml worker.rendered.yaml

az containerapp job create --resource-group rg-ermozhi-prod --yaml market-ingestion-job.rendered.yaml
az containerapp job create --resource-group rg-ermozhi-prod --yaml cleanup-job.rendered.yaml
```
Then assign the Managed Identity RBAC roles from Section 2 to each app/job's `identity.principalId`.

### Step 4: Register Meta Webhooks & Smoke Test
Configure the Meta App Dashboard callbacks using the `ermozhi-gateway` HTTPS FQDN:
- **Webhook callback URL:** `https://<gateway-fqdn>/api/v1/channels/meta-whatsapp/webhook`
- **Status callback URL:** `https://<gateway-fqdn>/api/v1/channels/meta-whatsapp/status`
- **Verify token:** value of `meta-verify-token`

Verify health probes:
```bash
curl -fsS https://<gateway-fqdn>/api/v1/health/live
curl -fsS https://<gateway-fqdn>/api/v1/health/ready
```

---

## 5. Zero-Downtime AES-256-GCM Key Rotation

`AesGcmTargetCipher` encrypts using `ACTIVE_ENCRYPTION_KEY_ID` and decrypts using `envelope.key_id` looked up inside `TARGET_ENCRYPTION_KEYS_JSON`. To rotate without dropping queued messages:

1. Generate a new 32-byte base64 key (`k2`).
2. Update Key Vault secret `target-encryption-keys-json` to include **both** keys: `{"k1":"<old>","k2":"<new>"}`.
3. Restart `ermozhi-worker` and `ermozhi-gateway` revisions so both hold `k1` and `k2`.
4. Update Key Vault secret `active-encryption-key-id` to `k2` and create a new `ermozhi-gateway` revision (new envelopes encrypt with `k2`; in-flight `k1` envelopes still decrypt cleanly).
5. Once `inbound-work` and `inbound-dlq` contain zero `k1` messages (and after the retention window), remove `k1` from `target-encryption-keys-json` and roll both apps.

---

## 6. Operator DLQ Replay CLI

Messages hitting `dequeue_count >= 5` are moved by `ermozhi-worker` to `inbound-dlq`. Inspect and replay them using [`src/tools/replay.py`](../../src/tools/replay.py):

```bash
# List dead-lettered messages
python -m src.tools.replay --list-dlq

# Replay a specific DLQ message back onto inbound-work
python -m src.tools.replay \
  --replay-dlq "<dlq_message_id>" \
  --operator "operator_name" \
  --reason "Upstream Gemini quota reset"
```

Ensure `STORAGE_MODE=azure` and `STORAGE_ACCOUNT_NAME` (or `STORAGE_MODE=azurite` locally) are set in the operator shell with Managed Identity / RBAC access.

---

## 7. Telemetry, PII Redaction & Alerts

All logs route through root-handler `ContextCorrelationFilter` and `PIIMaskingFilter`, emitting structured JSON when `APP_ENV=production`. Raw phone numbers, Meta BSUIDs (`CC.<alphanum>`), Bearer/API tokens, and secret keys are automatically redacted before output.

Recommended Azure Monitor alerts:
1. **Gateway 5xx rate:** `> 2%` over 5 minutes (Sev 1).
2. **Dead-letter queue depth:** `inbound-dlq` approximate message count `> 0` (Sev 2).
3. **Stale market snapshot:** `latest_observation_date` older than `72` hours (Sev 2).
4. **Log ingestion guardrail:** Approach to `0.1 GB/day` cap (Sev 3).
