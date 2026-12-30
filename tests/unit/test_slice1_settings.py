"""Unit tests for centralized fail-fast AppSettings."""

from __future__ import annotations

import base64
import json
import os

import pytest
from pydantic import ValidationError

from src.settings import AppSettings, clear_settings_cache, get_settings


def _b64_key(length: int = 32) -> str:
    return base64.b64encode(os.urandom(length)).decode("ascii")


def _valid_prod_kwargs() -> dict[str, object]:
    return {
        "app_env": "production",
        "storage_mode": "azure",
        "storage_account_name": "stermozhiprod",
        "meta_dry_run": False,
        "meta_app_secret": "real_meta_secret",
        "meta_verify_token": "real_verify_token",
        "participant_hmac_key_b64": _b64_key(32),
        "target_encryption_keys_json": json.dumps({"k1": _b64_key(32)}),
        "active_encryption_key_id": "k1",
    }


def test_valid_production_settings_succeeds() -> None:
    settings = AppSettings(_env_file=None, **_valid_prod_kwargs())  # type: ignore[arg-type]
    assert settings.app_env == "production"
    assert settings.storage_mode == "azure"
    assert len(settings.participant_hmac_key_bytes()) == 32
    keyring = settings.parse_encryption_keyring()
    assert "k1" in keyring
    assert len(keyring["k1"]) == 32


@pytest.mark.parametrize(
    ("override", "expected_msg"),
    [
        ({"storage_mode": "azurite"}, "STORAGE_MODE must be 'azure'"),
        ({"storage_mode": "memory"}, "STORAGE_MODE must be 'azure'"),
        ({"storage_account_name": ""}, "STORAGE_ACCOUNT_NAME"),
        ({"meta_dry_run": True}, "META_DRY_RUN must be false"),
        ({"meta_app_secret": ""}, "META_APP_SECRET"),
        ({"meta_verify_token": "   "}, "META_VERIFY_TOKEN"),
        ({"participant_hmac_key_b64": ""}, "PARTICIPANT_HMAC_KEY_B64"),
        ({"participant_hmac_key_b64": _b64_key(8)}, "at least 16 bytes"),
        ({"target_encryption_keys_json": ""}, "TARGET_ENCRYPTION_KEYS_JSON"),
        ({"target_encryption_keys_json": "{bad-json"}, "invalid JSON"),
        ({"target_encryption_keys_json": json.dumps({"k1": _b64_key(16)})}, "exactly 32 bytes"),
        ({"active_encryption_key_id": ""}, "ACTIVE_ENCRYPTION_KEY_ID"),
        ({"active_encryption_key_id": "missing_key"}, "not present in"),
    ],
)
def test_production_rejects_invalid_or_missing_secrets(
    override: dict[str, object],
    expected_msg: str,
) -> None:
    kwargs = _valid_prod_kwargs()
    kwargs.update(override)
    with pytest.raises(ValidationError, match=expected_msg):
        AppSettings(_env_file=None, **kwargs)  # type: ignore[arg-type]


def test_development_allows_azurite_and_empty_secrets() -> None:
    settings = AppSettings(
        _env_file=None,
        app_env="development",
        storage_mode="azurite",
    )
    assert settings.app_env == "development"
    assert settings.storage_mode == "azurite"


def test_get_settings_cache_and_clear(monkeypatch: pytest.MonkeyPatch) -> None:
    clear_settings_cache()
    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("STORAGE_MODE", "memory")
    monkeypatch.setenv("RETENTION_DAYS", "45")
    s1 = get_settings()
    s2 = get_settings()
    assert s1 is s2
    assert s1.retention_days == 45

    clear_settings_cache()
    monkeypatch.setenv("RETENTION_DAYS", "60")
    s3 = get_settings()
    assert s3 is not s1
    assert s3.retention_days == 60
    clear_settings_cache()
