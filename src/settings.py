"""Centralized, fail-fast application settings powered by pydantic-settings."""

from __future__ import annotations

import base64
import binascii
import json
from functools import lru_cache
from typing import Literal

from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

AES_256_KEY_BYTES = 32
MIN_HMAC_KEY_BYTES = 16


def _decode_b64_bytes(value: str, field_name: str) -> bytes:
    """Decode strict base64 string into raw bytes, raising ValueError on failure."""
    try:
        return base64.b64decode(value.strip(), validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"{field_name} must be valid base64: {exc}") from exc


class AppSettings(BaseSettings):
    """Unified runtime configuration reconciled across gateway, worker, and jobs."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Runtime & Logging
    app_env: Literal["development", "test", "staging", "production"] = "production"
    port: int = Field(default=8080, ge=1, le=65535)
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    policy_path: str = "config/policies/turmeric_erode_v1.yaml"

    # Storage (Single Azure Storage Account: Blob + Queue + Table)
    storage_mode: Literal["azure", "azurite", "memory"] = "azure"
    storage_account_name: str = ""
    azurite_connection_string: str | None = None
    blob_container_market: str = "market"
    blob_container_audit: str = "audit"
    queue_inbound: str = "inbound-work"
    queue_dlq: str = "inbound-dlq"
    table_dedup: str = "InboundDedup"
    table_sessions: str = "ClarificationSessions"
    table_statuses: str = "DeliveryStatuses"
    retention_days: int = Field(default=30, ge=1, le=3650)

    # Meta WhatsApp Cloud API
    meta_app_secret: str = ""
    meta_verify_token: str = ""
    meta_access_token: str = ""
    meta_phone_number_id: str = ""
    meta_graph_api_version: str = "v23.0"
    meta_dry_run: bool = False

    # Cryptography & Privacy
    participant_hmac_key_b64: str = ""
    target_encryption_keys_json: str = ""
    active_encryption_key_id: str = ""

    # AI & Market Data
    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    gemini_timeout_seconds: float = Field(default=15.0, gt=0.0, le=120.0)
    data_gov_in_api_key: str = ""

    def parse_encryption_keyring(self) -> dict[str, bytes]:
        """Parse and validate AES-256-GCM keyring JSON mapping key_id -> 32 raw bytes."""
        raw = self.target_encryption_keys_json.strip()
        if not raw:
            raise ValueError("TARGET_ENCRYPTION_KEYS_JSON must not be empty.")
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"TARGET_ENCRYPTION_KEYS_JSON is invalid JSON: {exc}") from exc

        if not isinstance(parsed, dict) or not parsed:
            raise ValueError("TARGET_ENCRYPTION_KEYS_JSON must be a non-empty JSON object.")

        keyring: dict[str, bytes] = {}
        for key_id, b64_key in parsed.items():
            if not isinstance(key_id, str) or not key_id.strip():
                raise ValueError("Encryption keyring key IDs must be non-empty strings.")
            if not isinstance(b64_key, str) or not b64_key.strip():
                raise ValueError(f"Encryption key '{key_id}' must be a non-empty base64 string.")
            key_bytes = _decode_b64_bytes(b64_key, f"target_encryption_keys[{key_id}]")
            if len(key_bytes) != AES_256_KEY_BYTES:
                raise ValueError(
                    f"Encryption key '{key_id}' must decode to exactly "
                    f"{AES_256_KEY_BYTES} bytes (got {len(key_bytes)})."
                )
            keyring[key_id] = key_bytes
        return keyring

    def participant_hmac_key_bytes(self) -> bytes:
        """Decode and validate the participant HMAC-SHA256 key bytes."""
        raw = self.participant_hmac_key_b64.strip()
        if not raw:
            raise ValueError("PARTICIPANT_HMAC_KEY_B64 must not be empty.")
        key_bytes = _decode_b64_bytes(raw, "PARTICIPANT_HMAC_KEY_B64")
        if len(key_bytes) < MIN_HMAC_KEY_BYTES:
            raise ValueError(
                f"PARTICIPANT_HMAC_KEY_B64 must decode to at least "
                f"{MIN_HMAC_KEY_BYTES} bytes (got {len(key_bytes)})."
            )
        return key_bytes

    @model_validator(mode="after")
    def validate_production_invariants(self) -> AppSettings:
        """Enforce strict fail-closed invariants when running in production."""
        if self.app_env != "production":
            return self

        errors: list[str] = []

        if self.storage_mode != "azure":
            errors.append(
                f"STORAGE_MODE must be 'azure' in production (got '{self.storage_mode}')."
            )
        if not self.storage_account_name.strip():
            errors.append("STORAGE_ACCOUNT_NAME must be configured in production.")
        if self.meta_dry_run:
            errors.append("META_DRY_RUN must be false in production.")
        if not self.meta_app_secret.strip():
            errors.append("META_APP_SECRET must be configured in production.")
        if not self.meta_verify_token.strip():
            errors.append("META_VERIFY_TOKEN must be configured in production.")

        try:
            self.participant_hmac_key_bytes()
        except ValueError as exc:
            errors.append(str(exc))

        try:
            keyring = self.parse_encryption_keyring()
            active_id = self.active_encryption_key_id.strip()
            if not active_id:
                errors.append("ACTIVE_ENCRYPTION_KEY_ID must be configured in production.")
            elif active_id not in keyring:
                errors.append(
                    f"ACTIVE_ENCRYPTION_KEY_ID '{active_id}' is not present in "
                    "TARGET_ENCRYPTION_KEYS_JSON."
                )
        except ValueError as exc:
            errors.append(str(exc))

        if errors:
            joined = "; ".join(errors)
            raise ValueError(f"Invalid production configuration: {joined}")

        return self


@lru_cache(maxsize=1)
def get_settings() -> AppSettings:
    """Return cached singleton AppSettings loaded from environment / .env."""
    return AppSettings()


def clear_settings_cache() -> None:
    """Clear cached AppSettings (primarily for test isolation)."""
    get_settings.cache_clear()
