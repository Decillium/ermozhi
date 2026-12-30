# Contributing to Ermozhi

Thank you for helping improve market-price transparency for smallholder turmeric farmers in Erode.

## Development Setup

1. Install Python 3.11+ and [`uv`](https://docs.astral.sh/uv/).
2. Fork and clone the repository.
3. Install dependencies including dev tools:
   ```bash
   uv sync --extra dev
   ```
4. Copy `.env.example` to `.env` and populate local-only placeholder/generated keys. **Never commit `.env` or real credentials.**
5. Start Azurite for live storage integration testing:
   ```bash
   docker compose up -d azurite
   ```

## Architectural Rules

Please keep pull requests aligned with [`ARCHITECTURE_BLUEPRINT_V2.md`](ARCHITECTURE_BLUEPRINT_V2.md):

- **Policy over code:** Pricing thresholds, unit factors, and variety synonyms belong in [`config/policies/turmeric_erode_v1.yaml`](config/policies/turmeric_erode_v1.yaml), not hardcoded in Python.
- **SOLID & Protocols:** Depend on narrow `typing.Protocol` interfaces in `src/platform/ports.py` rather than concrete Azure adapters.
- **Async I/O & Exact Money:** Use async HTTP/Azure clients (`httpx.AsyncClient`, `azure.*.aio`) and `Decimal` for monetary/unit math.
- **Privacy by default:** Never log cleartext phone numbers, Meta BSUIDs, raw webhook bodies, or API keys. Pass `participant_ref` hashes instead.
- **Env var parity:** Any new setting added to `src/settings.py` that is deployed to Azure must stay aligned with `deploy/azure/*.yaml` (enforced by `tests/unit/test_slice8_deploy_parity.py`).

## Verification Before Opening a PR

All pull requests run these checks in GitHub Actions (`.github/workflows/ci.yml`):

```bash
uv run ruff check src tests
uv run ruff format --check src tests
uv run mypy --strict src tests
uv run pytest
```

With Azurite running, also confirm live storage integration tests pass:

```bash
uv run pytest tests/integration -m integration
```

## Pull Request Guidelines

- Keep PRs small, focused, and independently testable.
- Include unit tests for new behavior and regressions.
- Update `CHANGELOG.md` and documentation when changing configuration, contracts, or operations steps.
- Follow the [Code of Conduct](CODE_OF_CONDUCT.md).
