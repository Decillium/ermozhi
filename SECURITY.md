# Security Policy

## Supported Versions

| Version | Supported |
|---|---|
| `2.0.x` | Yes |
| `< 2.0` | No (legacy prototype) |

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public GitHub issues.**

If you discover a vulnerability—especially relating to webhook HMAC verification, AES-256-GCM target encryption, PII leakage in logs/storage, SSRF/media validation, or prompt-injection bypasses—please report it privately to the repository maintainers via GitHub Private Vulnerability Reporting (Security tab) or directly to the project lead at GDG Coimbatore.

Include:
- A clear description of the vulnerability and potential impact.
- Steps or a minimal test case to reproduce the issue.
- Suggested remediation if available.

We aim to acknowledge reports within **72 hours** and publish a coordinated fix once validated.

## Security Architecture Highlights (v2)

- **Fail-Closed Auth & Config:** Production startup rejects non-`azure` storage, `META_DRY_RUN=true`, missing Meta secrets, missing HMAC key, or invalid AES-256-GCM 32-byte keyrings (`src/settings.py`).
- **Signed Ingress & Status:** Both `/api/v1/channels/meta-whatsapp/webhook` and `/api/v1/channels/meta-whatsapp/status` require valid `X-Hub-Signature-256` HMAC-SHA256 signatures verified via `hmac.compare_digest`.
- **Two-Stage Prompt-Injection Defense:** Stage 1A deterministic gate drops spam floods and short-circuits `HIGH_RISK` inputs to a fixed refusal template with zero LLM calls; Stage 1B isolates untrusted text with per-request random nonce delimiters and enforces `security_classification` in Gemini's structured JSON schema.
- **PII Minimization:** Permanent logs, audit blobs, and tables store only keyed HMAC-SHA256 `participant_ref` values. Ephemeral delivery targets (Meta BSUID or E.164 phone) are encrypted with AES-256-GCM + AAD binding and decrypted only in memory immediately before sending.
- **Media & SSRF Guards:** Inbound media fetches enforce HTTPS allowlists, private-IP blocking, no redirects, streaming byte caps (`16 MB`), and MIME validation. Outbound voice uploads directly to Meta's Media API without public Blob SAS URLs.
- **Zero-Trust Cloud:** Single Storage Account (`allowBlobPublicAccess: false`, `TLS1_2`), Managed Identity RBAC, RBAC Key Vault with purge protection, non-root `readOnlyRootFilesystem` containers.
