"""Fail-closed async Azure Storage client factory (Managed Identity in prod, Azurite locally)."""

from __future__ import annotations

from dataclasses import dataclass

from azure.data.tables.aio import TableServiceClient
from azure.identity.aio import DefaultAzureCredential
from azure.storage.blob.aio import BlobServiceClient
from azure.storage.queue.aio import QueueServiceClient

from src.platform.ports import StorageAuthError
from src.settings import AppSettings


@dataclass
class AzureStorageClients:
    """Lifecycle-managed bundle of async clients for one Azure Storage Account."""

    blob_service: BlobServiceClient
    queue_service: QueueServiceClient
    table_service: TableServiceClient
    credential: DefaultAzureCredential | None = None

    async def close(self) -> None:
        """Close all underlying aiohttp transports and credential sessions."""
        await self.blob_service.close()
        await self.queue_service.close()
        await self.table_service.close()
        if self.credential is not None:
            await self.credential.close()


def create_azure_storage_clients(settings: AppSettings) -> AzureStorageClients:
    """Construct async Blob/Queue/Table clients with strict fail-closed auth rules.

    - `azure` mode: Managed Identity (`DefaultAzureCredential`) against account endpoints.
    - `azurite` mode: connection string allowed ONLY when `app_env != "production"`.
    - `memory` mode (or any unknown mode): raises `StorageAuthError` (use fakes directly).
    - Zero local filesystem fallback exists anywhere.
    """
    if settings.storage_mode == "azure":
        account = settings.storage_account_name.strip()
        if not account:
            raise StorageAuthError("STORAGE_ACCOUNT_NAME is required when STORAGE_MODE='azure'.")

        credential = DefaultAzureCredential()
        blob_url = f"https://{account}.blob.core.windows.net"
        queue_url = f"https://{account}.queue.core.windows.net"
        table_url = f"https://{account}.table.core.windows.net"

        return AzureStorageClients(
            blob_service=BlobServiceClient(account_url=blob_url, credential=credential),
            queue_service=QueueServiceClient(account_url=queue_url, credential=credential),
            table_service=TableServiceClient(endpoint=table_url, credential=credential),
            credential=credential,
        )

    if settings.storage_mode == "azurite":
        if settings.app_env == "production":
            raise StorageAuthError(
                "STORAGE_MODE='azurite' is strictly prohibited when APP_ENV='production'."
            )
        conn_str = (settings.azurite_connection_string or "").strip()
        if not conn_str:
            raise StorageAuthError(
                "AZURITE_CONNECTION_STRING must be set when STORAGE_MODE='azurite'."
            )
        return AzureStorageClients(
            blob_service=BlobServiceClient.from_connection_string(conn_str),
            queue_service=QueueServiceClient.from_connection_string(conn_str),
            table_service=TableServiceClient.from_connection_string(conn_str),
            credential=None,
        )

    raise StorageAuthError(
        f"Cannot create Azure Storage clients for STORAGE_MODE='{settings.storage_mode}'."
    )
