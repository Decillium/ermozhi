# Ermozhi WhatsApp Pipeline — Production RCA

Date: 2026-10-06  
Repository: `E:\Program Files\vs code\Decillium_farmerProduct`

## Scope and verification boundary

This report is based on the supplied production-debugging prompt and a complete static scan of the repository's deployment, source, test, and operational-documentation files. Azure CLI is not installed in the current environment, so live Meta delivery status, deployed environment variables, Container App logs, and production blob contents could not be independently verified here.

The original investigation made no application-code changes; the diagnostic instrumentation described below was subsequently applied.

## Diagnostic instrumentation applied

The requested trace logging has now been added to the project:

* Gateway entry, raw-body capture, signature header, signature success/failure.
* Canonical message creation and storage write start/success/failure.
* Worker startup, inbox polling, and work-item discovery.
* Gemini request start and response receipt for text and audio paths.

The modified files are `src/gateway/routes/meta.py`, `src/worker/lease_manager.py`, `src/worker/jobs/reconciliation.py`, and `src/intelligence/adapter.py`.

The local test suite passes: **158 passed, 1 warning**.

Live production logs and a real WhatsApp reply remain unverified because Azure runtime access is not available in this environment.

## Executive conclusion

The repository contains several independent blockers. The highest-confidence blocker is the storage integration contract:

* Azure deployment manifests provide `STORAGE_ACCOUNT_NAME`.
* `BlobStorageRepository` only enables Azure Blob mode when `AZURE_STORAGE_CONNECTION_STRING` is present.
* `requirements.txt` does not install `azure-storage-blob` or `azure-identity`.
* The repository silently falls back to local filesystem storage.

Therefore, the gateway can acknowledge a request while writing to ephemeral Container App storage, or fail when the filesystem is read-only. Azure containers then remain empty.

There are additional blockers that would prevent a reply even after storage is fixed:

1. Bicep provisions only a `market` container; `events/`, `inbox/`, and `work/` are prefixes within that container, not separate containers.
2. The worker Container App starts the shared FastAPI Docker command and has no worker polling entrypoint.
3. The reconciliation module has no executable `__main__` invocation.
4. The worker sends the hashed `participant_ref` to Meta instead of the original WhatsApp phone number.

## Root-cause ranking

| Rank | Hypothesis | Confidence | Evidence |
|---|---|---:|---|
| 1 | Azure Blob client is not active in the deployed image | 95% | Deployment sets only `STORAGE_ACCOUNT_NAME`; repository reads only `AZURE_STORAGE_CONNECTION_STRING`; Azure SDK dependencies are absent. |
| 2 | Operators are inspecting nonexistent containers | 98% | Bicep creates only `market`; application paths are prefixes such as `events/...` and `inbox/...`. |
| 3 | No production worker processing loop is running | 98% | Dockerfile launches Uvicorn; worker YAML does not override command. |
| 4 | Scheduled reconciliation job exits without processing | 98% | `src.worker.jobs.reconciliation` defines the class but does not invoke `run_reconciliation()`. |
| 5 | Outbound Meta recipient is invalid | 99% | Gateway hashes the sender into `participant_ref`; worker passes that hash as `to_phone`. |
| 6 | Readiness probe can be falsely healthy | 95% | Readiness writes and reads a probe through the same fallback repository. |
| 7 | Meta signature rejection | 20% | Signature implementation is structurally correct; live delivery status and secret equality remain unverified. |

The percentages are code-based confidence estimates, not live telemetry measurements.

## Current system flow

```mermaid
flowchart LR
    Meta[Meta WhatsApp Cloud API]
    Gateway[ermozhi-gateway]
    Store[EventStore]
    Blob[(Azure Blob Storage)]
    Worker[ermozhi-worker]
    Gemini[Gemini]
    Decision[Decision Engine]
    Language[Language and TTS]
    Outbound[Meta Graph API]

    Meta -->|signed webhook| Gateway
    Gateway --> Store
    Store -->|events / inbox / index| Blob
    Worker -->|expected inbox polling| Blob
    Worker --> Gemini --> Decision --> Language --> Outbound --> Meta
```

The expected flow is not the deployed flow because storage activation and worker execution are incomplete.

## Data flow

```mermaid
flowchart TD
    Payload[Meta JSON payload]
    Canonical[CanonicalInboundMessage]
    Event[market/events/YYYY/MM/DD/id.json]
    Inbox[market/inbox/id.json]
    Index[market/index/providers/...]
    Active[market/work/active/id.json]
    Reply[Generated response]

    Payload --> Canonical
    Canonical --> Event
    Canonical --> Inbox
    Canonical --> Index
    Inbox --> Active --> Reply
```

## Key evidence locations

* [Gateway deployment](deploy/azure/gateway.yaml): only `STORAGE_ACCOUNT_NAME` is configured.
* [Worker deployment](deploy/azure/worker.yaml): no worker command is configured.
* [Azure environment](deploy/azure/environment.bicep): only the `market` blob container is created.
* [Storage repository](src/data/storage/blob_repo.py): connection-string-only Azure activation and filesystem fallback.
* [Event store](src/platform/storage/event_store.py): event, inbox, and provider-index writes.
* [Webhook route](src/gateway/routes/meta.py): signature verification, payload parsing, and hashed participant reference.
* [Worker pipeline](src/worker/pipeline.py): outbound recipient selection.
* [Reconciliation job](src/worker/jobs/reconciliation.py): reconciliation implementation without an executable entrypoint.
* [Dockerfile](Dockerfile): default Uvicorn command.

## Exact production checks

Replace `<RESOURCE_GROUP>` with the actual resource group.

### Inspect deployed environment variables

```powershell
az containerapp show `
  --name ermozhi-gateway `
  --resource-group <RESOURCE_GROUP> `
  --query "properties.template.containers[0].env"

az containerapp show `
  --name ermozhi-worker `
  --resource-group <RESOURCE_GROUP> `
  --query "properties.template.containers[0].env"
```

Confirm whether `AZURE_STORAGE_CONNECTION_STRING` exists. Also inspect the actual image command:

```powershell
az containerapp show `
  --name ermozhi-worker `
  --resource-group <RESOURCE_GROUP> `
  --query "properties.template.containers[0].command"
```

### Inspect the correct storage location

```powershell
az storage container list `
  --account-name stnrjvste3iwbdq `
  --auth-mode login `
  --output table

az storage blob list `
  --account-name stnrjvste3iwbdq `
  --container-name market `
  --prefix inbox/ `
  --auth-mode login `
  --output table

az storage blob list `
  --account-name stnrjvste3iwbdq `
  --container-name market `
  --prefix events/ `
  --auth-mode login `
  --output table

az storage blob list `
  --account-name stnrjvste3iwbdq `
  --container-name market `
  --prefix work/ `
  --auth-mode login `
  --output table
```

### Inspect logs when the CLI extension works

```powershell
az containerapp logs show `
  --name ermozhi-gateway `
  --resource-group <RESOURCE_GROUP> `
  --type console `
  --tail 200

az containerapp logs show `
  --name ermozhi-worker `
  --resource-group <RESOURCE_GROUP> `
  --type console `
  --tail 200
```

Search for `azure-storage-blob package not installed`, `using filesystem storage`, `Durable event committed`, and `Failed to persist event`.

### Verify Managed Identity permissions

```powershell
$principalId = az containerapp show `
  --name ermozhi-gateway `
  --resource-group <RESOURCE_GROUP> `
  --query identity.principalId `
  --output tsv

$storageId = az storage account show `
  --name stnrjvste3iwbdq `
  --resource-group <RESOURCE_GROUP> `
  --query id `
  --output tsv

az role assignment list `
  --assignee $principalId `
  --scope $storageId `
  --output table
```

Expected role: `Storage Blob Data Contributor`.

## Phase-by-phase conclusion

### Phase 1 — Webhook reception

The supplied prompt confirms GET verification works, but that does not prove Meta POST delivery. The current repository does not expose a durable ingress counter or correlation log sufficient to prove whether Meta received 200, 403, or 500 for the real message.

Required evidence: Meta webhook delivery dashboard or gateway access logs showing the POST status.

### Phase 2 — Signature verification

The implementation uses the raw request body, requires `sha256=`, computes HMAC-SHA256, and uses constant-time comparison. The manual unsigned POST returning 403 proves the guard is active, but not that the production app secret matches Meta.

Required evidence: a real Meta delivery request with the recorded status and a redacted signature-validation result. Never log the secret or full signature.

### Phase 3 — Route execution

The route reaches `EventStore.persist_inbound_message()` only after signature verification and JSON parsing. There is no durable route-stage marker, so runtime logs are required to prove the real request reached persistence.

### Phase 4 — Storage

This is the highest-confidence failure area. The code and manifests disagree on how Azure storage is configured. The fallback also allows a false-positive readiness response.

### Phase 5 — Worker

Even if an inbox item exists, the deployed worker image is configured to run FastAPI rather than a worker loop, and the scheduled reconciliation module does not execute its class. A reply therefore cannot be expected from the current deployment artifact.

## Required redesign, without changing the functional product intent

1. Use Azure Blob Storage with Managed Identity and `DefaultAzureCredential`/`ManagedIdentityCredential`.
2. Install and pin `azure-storage-blob` and `azure-identity`.
3. Keep the existing `market` container and treat `events/`, `inbox/`, `index/`, `work/`, and `media/` as prefixes, or explicitly redesign both Bicep and repository code to use separate containers. Do not mix the two models.
4. Remove production filesystem fallback; fail readiness when Azure storage is unavailable.
5. Deploy an explicit worker process or a queue-triggered job.
6. Make the reconciliation command invoke one reconciliation cycle.
7. Preserve the real WhatsApp recipient separately from the hashed internal participant reference.
8. Add an end-to-end test covering signed webhook, Azure persistence, worker processing, and Meta outbound delivery.

## Minimal path to a working reply

```text
Signed Meta POST
  -> gateway validates signature
  -> BlobServiceClient writes market/events and market/inbox
  -> worker process leases market/inbox item
  -> Gemini extracts intent and fields
  -> Decision Engine evaluates snapshot
  -> Language/TTS builds response
  -> Meta client sends to original WhatsApp phone number
```

The first live verification should be performed after storage and worker corrections. Until then, a healthy gateway and successful webhook verification are insufficient evidence of end-to-end health.
