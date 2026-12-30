"""Async Azure Blob Storage adapter implementing `ObjectStore`."""

from __future__ import annotations

import contextlib
import json
import logging
from collections.abc import Iterable
from typing import Any

from azure.core import MatchConditions
from azure.core.exceptions import (
    HttpResponseError,
    ResourceExistsError,
    ResourceModifiedError,
    ResourceNotFoundError,
)
from azure.storage.blob import ContentSettings
from azure.storage.blob.aio import BlobServiceClient

from src.platform.azure_storage.paths import (
    validate_blob_path,
    validate_blob_prefix,
    validate_container_name,
)
from src.platform.ports import ConcurrencyConflictError, StorageError

logger = logging.getLogger(__name__)


class AsyncAzureBlobStore:
    """Passwordless async Azure Blob Storage implementation of `ObjectStore`."""

    def __init__(
        self,
        service_client: BlobServiceClient,
        *,
        containers: Iterable[str] = ("market", "audit"),
    ) -> None:
        self._service = service_client
        self._containers = tuple(validate_container_name(c) for c in containers)

    async def ensure_containers(self) -> None:
        """Idempotently create configured containers (used by local Azurite/bootstrap)."""
        for container in self._containers:
            client = self._service.get_container_client(container)
            with contextlib.suppress(ResourceExistsError):
                await client.create_container()

    async def put_json(
        self,
        container: str,
        path: str,
        data: Any,
        *,
        if_match: str | None = None,
    ) -> str:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

        blob_client = self._service.get_container_client(safe_container).get_blob_client(safe_path)
        kwargs: dict[str, Any] = {
            "overwrite": True,
            "content_settings": ContentSettings(content_type="application/json; charset=utf-8"),
        }
        if if_match is not None:
            kwargs["etag"] = if_match
            kwargs["match_condition"] = MatchConditions.IfNotModified

        try:
            result = await blob_client.upload_blob(payload, **kwargs)
            return str(result.get("etag", ""))
        except ResourceModifiedError as exc:
            raise ConcurrencyConflictError(
                f"ETag mismatch writing '{safe_container}/{safe_path}'."
            ) from exc
        except HttpResponseError as exc:
            if exc.status_code == 412:
                raise ConcurrencyConflictError(
                    f"Precondition failed writing '{safe_container}/{safe_path}'."
                ) from exc
            raise StorageError(f"Blob upload failed for '{safe_container}/{safe_path}'") from exc

    async def get_json(
        self,
        container: str,
        path: str,
    ) -> tuple[Any | None, str | None]:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        blob_client = self._service.get_container_client(safe_container).get_blob_client(safe_path)

        try:
            stream = await blob_client.download_blob()
            raw = await stream.readall()
            etag = stream.properties.etag if stream.properties else None
            return json.loads(raw.decode("utf-8")), etag
        except ResourceNotFoundError:
            return None, None
        except (HttpResponseError, json.JSONDecodeError) as exc:
            raise StorageError(f"Blob JSON read failed for '{safe_container}/{safe_path}'") from exc

    async def put_bytes(
        self,
        container: str,
        path: str,
        data: bytes,
        *,
        content_type: str,
    ) -> str:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        blob_client = self._service.get_container_client(safe_container).get_blob_client(safe_path)
        try:
            result = await blob_client.upload_blob(
                data,
                overwrite=True,
                content_settings=ContentSettings(content_type=content_type),
            )
            return str(result.get("etag", ""))
        except HttpResponseError as exc:
            raise StorageError(f"Blob upload failed for '{safe_container}/{safe_path}'") from exc

    async def get_bytes(self, container: str, path: str) -> bytes | None:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        blob_client = self._service.get_container_client(safe_container).get_blob_client(safe_path)
        try:
            stream = await blob_client.download_blob()
            data = await stream.readall()
            return bytes(data)
        except ResourceNotFoundError:
            return None
        except HttpResponseError as exc:
            raise StorageError(f"Blob read failed for '{safe_container}/{safe_path}'") from exc

    async def exists(self, container: str, path: str) -> bool:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        blob_client = self._service.get_container_client(safe_container).get_blob_client(safe_path)
        try:
            return bool(await blob_client.exists())
        except HttpResponseError as exc:
            raise StorageError(
                f"Blob exists check failed for '{safe_container}/{safe_path}'"
            ) from exc

    async def list_prefix(
        self,
        container: str,
        prefix: str,
        *,
        limit: int | None = None,
    ) -> list[str]:
        safe_container = validate_container_name(container)
        safe_prefix = validate_blob_prefix(prefix)
        container_client = self._service.get_container_client(safe_container)
        results: list[str] = []
        try:
            async for blob in container_client.list_blobs(name_starts_with=safe_prefix or None):
                results.append(str(blob.name))
                if limit is not None and len(results) >= limit:
                    break
            return results
        except HttpResponseError as exc:
            raise StorageError(f"Blob listing failed for '{safe_container}/{safe_prefix}'") from exc

    async def delete(self, container: str, path: str) -> bool:
        safe_container = validate_container_name(container)
        safe_path = validate_blob_path(path)
        blob_client = self._service.get_container_client(safe_container).get_blob_client(safe_path)
        try:
            await blob_client.delete_blob()
            return True
        except ResourceNotFoundError:
            return False
        except HttpResponseError as exc:
            raise StorageError(f"Blob delete failed for '{safe_container}/{safe_path}'") from exc

    async def ping(self) -> bool:
        """Read-only readiness check verifying container metadata (zero blob writes)."""
        try:
            for container in self._containers:
                await self._service.get_container_client(container).get_container_properties()
            return True
        except Exception as exc:
            logger.warning("Blob store readiness ping failed: %s", type(exc).__name__)
            return False

    async def close(self) -> None:
        await self._service.close()
