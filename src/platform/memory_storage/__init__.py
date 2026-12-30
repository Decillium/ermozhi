"""In-memory test doubles implementing `src.platform.ports` with faithful semantics."""

from src.platform.memory_storage.fakes import (
    InMemoryDedupStore,
    InMemoryObjectStore,
    InMemoryQueueMessage,
    InMemorySessionStore,
    InMemoryStatusStore,
    InMemoryWorkQueue,
)

__all__ = [
    "InMemoryDedupStore",
    "InMemoryObjectStore",
    "InMemoryQueueMessage",
    "InMemorySessionStore",
    "InMemoryStatusStore",
    "InMemoryWorkQueue",
]
