"""Async single-account Azure Storage adapters (Blob, Queue, Table)."""

from src.platform.azure_storage.auth import AzureStorageClients, create_azure_storage_clients
from src.platform.azure_storage.blob_store import AsyncAzureBlobStore
from src.platform.azure_storage.paths import (
    BlobPathBuilder,
    UnsafeStoragePathError,
    validate_blob_path,
    validate_blob_prefix,
    validate_container_name,
    validate_table_key,
)
from src.platform.azure_storage.queue_store import (
    MAX_QUEUE_RAW_JSON_BYTES,
    AsyncAzureWorkQueue,
    AzureQueueMessage,
)
from src.platform.azure_storage.table_dedup import AsyncAzureDedupStore
from src.platform.azure_storage.table_session import AsyncAzureSessionStore
from src.platform.azure_storage.table_status import AsyncAzureStatusStore

__all__ = [
    "MAX_QUEUE_RAW_JSON_BYTES",
    "AsyncAzureBlobStore",
    "AsyncAzureDedupStore",
    "AsyncAzureSessionStore",
    "AsyncAzureStatusStore",
    "AsyncAzureWorkQueue",
    "AzureQueueMessage",
    "AzureStorageClients",
    "BlobPathBuilder",
    "UnsafeStoragePathError",
    "create_azure_storage_clients",
    "validate_blob_path",
    "validate_blob_prefix",
    "validate_container_name",
    "validate_table_key",
]
