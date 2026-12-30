"""Safe blob path, Azure Table key validators, and canonical path builders."""

from __future__ import annotations

import re
from datetime import date, datetime

from src.platform.ports import StorageError

# Azure Table keys forbid: / \ # ? and control chars (U+0000-001F, U+007F-009F)
_TABLE_KEY_FORBIDDEN_RE: re.Pattern[str] = re.compile(r"[/\\#?\x00-\x1f\x7f-\x9f]")
_BLOB_SEGMENT_RE: re.Pattern[str] = re.compile(r"^[A-Za-z0-9._=-]+$")
_CONTAINER_NAME_RE: re.Pattern[str] = re.compile(r"^[a-z0-9](?:[a-z0-9-]{1,61}[a-z0-9])$")


class UnsafeStoragePathError(StorageError):
    """Raised when a blob path, container name, or table key fails validation."""


def validate_container_name(container: str) -> str:
    """Validate Azure Blob container naming rules."""
    if not isinstance(container, str) or not _CONTAINER_NAME_RE.fullmatch(container):
        raise UnsafeStoragePathError(f"Invalid Azure Blob container name: '{container}'.")
    if "--" in container:
        raise UnsafeStoragePathError(f"Container name must not contain '--': '{container}'.")
    return container


def validate_blob_path(path: str) -> str:
    """Validate a relative blob path, blocking traversal, leading `/`, and control chars."""
    if not isinstance(path, str) or not path:
        raise UnsafeStoragePathError("Blob path must be a non-empty string.")
    if path.startswith("/") or path.startswith("\\") or "\\" in path:
        raise UnsafeStoragePathError(f"Blob path must be relative with '/': '{path}'.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in path):
        raise UnsafeStoragePathError(f"Blob path contains control characters: '{path}'.")

    segments = path.split("/")
    for seg in segments:
        if not seg or seg in {".", ".."} or ".." in seg:
            raise UnsafeStoragePathError(f"Unsafe segment in blob path: '{path}'.")
        if not _BLOB_SEGMENT_RE.fullmatch(seg):
            raise UnsafeStoragePathError(
                f"Invalid characters in blob path segment '{seg}' of '{path}'."
            )
    return path


def validate_blob_prefix(prefix: str) -> str:
    """Validate a blob listing prefix (allows empty string or trailing `/`)."""
    if prefix == "":
        return ""
    trimmed = prefix.rstrip("/")
    if not trimmed:
        raise UnsafeStoragePathError(f"Unsafe blob prefix: '{prefix}'.")
    validate_blob_path(trimmed)
    return prefix


def validate_table_key(value: str, *, field_name: str = "table_key") -> str:
    """Validate an Azure Table PartitionKey or RowKey against forbidden chars."""
    if not isinstance(value, str) or not value or value.strip() != value:
        raise UnsafeStoragePathError(f"Invalid empty or padded {field_name}.")
    if len(value) > 256:
        raise UnsafeStoragePathError(f"{field_name} exceeds maximum length of 256 characters.")
    if _TABLE_KEY_FORBIDDEN_RE.search(value) or ".." in value:
        raise UnsafeStoragePathError(f"Unsafe characters in {field_name}: '{value}'.")
    return value


def _date_parts(dt: datetime | date | str) -> tuple[str, str, str]:
    if isinstance(dt, str):
        parsed = date.fromisoformat(dt.split("T", 1)[0])
        return f"{parsed.year:04d}", f"{parsed.month:02d}", f"{parsed.day:02d}"
    return f"{dt.year:04d}", f"{dt.month:02d}", f"{dt.day:02d}"


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-z0-9_-]+", "_", value.strip().lower()).strip("_")
    if not cleaned:
        raise UnsafeStoragePathError(f"Path slug cannot be empty (input='{value}').")
    return cleaned


class BlobPathBuilder:
    """Canonical safe blob path builder for `market` and `audit` containers."""

    @staticmethod
    def market_raw_path(source: str, dt: datetime | date | str, batch_id: str) -> str:
        yyyy, mm, dd = _date_parts(dt)
        return validate_blob_path(f"raw/{_slug(source)}/{yyyy}/{mm}/{dd}/{_slug(batch_id)}.json")

    @staticmethod
    def market_curated_path(
        commodity: str,
        state: str,
        district: str,
        year: int,
        month: int,
    ) -> str:
        return validate_blob_path(
            f"curated/{_slug(commodity)}/{_slug(state)}/{_slug(district)}"
            f"/{year:04d}/{month:02d}.json"
        )

    @staticmethod
    def market_snapshot_latest_path(commodity: str, variety: str, district: str) -> str:
        return validate_blob_path(
            f"snapshots/{_slug(commodity)}/{_slug(variety)}/{_slug(district)}/latest.json"
        )

    @staticmethod
    def market_snapshot_versioned_path(
        commodity: str,
        variety: str,
        district: str,
        timestamp_str: str,
        batch_id: str,
    ) -> str:
        return validate_blob_path(
            f"snapshots/{_slug(commodity)}/{_slug(variety)}/{_slug(district)}"
            f"/snapshot_{_slug(timestamp_str)}_{_slug(batch_id)}.json"
        )

    @staticmethod
    def market_quarantine_path(batch_id: str) -> str:
        return validate_blob_path(f"quarantine/{_slug(batch_id)}.json")

    @staticmethod
    def audit_event_path(dt: datetime | date | str, message_id: str) -> str:
        yyyy, mm, dd = _date_parts(dt)
        return validate_blob_path(f"events/{yyyy}/{mm}/{dd}/{validate_table_key(message_id)}.json")

    @staticmethod
    def audit_dlq_path(dt: datetime | date | str, message_id: str) -> str:
        yyyy, mm, dd = _date_parts(dt)
        return validate_blob_path(f"dlq/{yyyy}/{mm}/{dd}/{validate_table_key(message_id)}.json")
