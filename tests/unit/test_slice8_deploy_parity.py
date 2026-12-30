"""Automated parity tests ensuring Azure IaC and ACA YAML manifests match `AppSettings`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from src.settings import AppSettings

DEPLOY_DIR = Path("deploy/azure")
JOBS_DIR = DEPLOY_DIR / "jobs"

ACA_MANIFESTS: tuple[Path, ...] = (
    DEPLOY_DIR / "gateway.yaml",
    DEPLOY_DIR / "worker.yaml",
    JOBS_DIR / "market-ingestion-job.yaml",
    JOBS_DIR / "cleanup-job.yaml",
)


def _load_yaml(path: Path) -> dict[str, Any]:
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    return data


def test_reconciliation_job_removed() -> None:
    assert not (JOBS_DIR / "reconciliation-job.yaml").exists()


@pytest.mark.parametrize("manifest_path", ACA_MANIFESTS)
def test_every_env_var_matches_app_settings_field(manifest_path: Path) -> None:
    manifest = _load_yaml(manifest_path)
    container = manifest["properties"]["template"]["containers"][0]
    env_entries: list[dict[str, Any]] = container.get("env", [])
    valid_fields = {name.upper() for name in AppSettings.model_fields}

    for entry in env_entries:
        env_name = str(entry["name"])
        assert env_name in valid_fields, (
            f"Env var '{env_name}' in {manifest_path} does not match any AppSettings field!"
        )


def test_worker_manifest_command_keda_scaler_and_scale_to_zero() -> None:
    worker = _load_yaml(DEPLOY_DIR / "worker.yaml")
    container = worker["properties"]["template"]["containers"][0]
    assert container["command"] == ["python", "-m", "src.worker"]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["runAsNonRoot"] is True

    scale = worker["properties"]["template"]["scale"]
    assert scale["minReplicas"] == 0
    assert scale["maxReplicas"] >= 1

    rules = scale["rules"]
    assert len(rules) == 1
    assert rules[0]["type"] == "azure-queue"
    assert rules[0]["identity"] == "system"
    assert rules[0]["metadata"]["queueName"] == "inbound-work"
    assert rules[0]["metadata"]["accountName"] == "${STORAGE_ACCOUNT_NAME}"


def test_gateway_manifest_probes_security_and_scale_to_zero() -> None:
    gateway = _load_yaml(DEPLOY_DIR / "gateway.yaml")
    container = gateway["properties"]["template"]["containers"][0]
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["runAsNonRoot"] is True
    assert gateway["properties"]["template"]["scale"]["minReplicas"] == 0

    probe_paths = [p["httpGet"]["path"] for p in container["probes"]]
    assert "/api/v1/health/live" in probe_paths
    assert "/api/v1/health/ready" in probe_paths


def test_job_manifests_have_explicit_module_commands() -> None:
    ing = _load_yaml(JOBS_DIR / "market-ingestion-job.yaml")
    assert ing["properties"]["template"]["containers"][0]["command"] == [
        "python",
        "-m",
        "src.data.ingestion.runner",
    ]
    cleanup = _load_yaml(JOBS_DIR / "cleanup-job.yaml")
    assert cleanup["properties"]["template"]["containers"][0]["command"] == [
        "python",
        "-m",
        "src.worker.jobs.cleanup",
    ]


def test_bicep_provisions_single_account_blob_queue_table_and_log_cap() -> None:
    bicep = (DEPLOY_DIR / "environment.bicep").read_text(encoding="utf-8")

    # Blob containers
    assert "name: 'market'" in bicep
    assert "name: 'audit'" in bicep
    # Storage Queues
    assert "name: 'inbound-work'" in bicep
    assert "name: 'inbound-dlq'" in bicep
    # Storage Tables
    assert "name: 'InboundDedup'" in bicep
    assert "name: 'ClarificationSessions'" in bicep
    assert "name: 'DeliveryStatuses'" in bicep
    # Cost & security guardrails
    assert "dailyQuotaGb" in bicep
    assert "allowBlobPublicAccess: false" in bicep
    assert "minimumTlsVersion: 'TLS1_2'" in bicep
    assert "enableRbacAuthorization: true" in bicep
