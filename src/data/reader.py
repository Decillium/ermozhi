"""Async bounded LRU + TTL market snapshot reader backed by `ObjectStore`."""

from __future__ import annotations

import asyncio
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from decimal import Decimal

from src.contracts.v1 import (
    DataFreshnessState,
    MarketAggregates,
    MarketDataSnapshot,
)
from src.platform.azure_storage import BlobPathBuilder
from src.platform.ports import ObjectStore

logger = logging.getLogger(__name__)


class MarketSnapshotReader:
    """Read-only async snapshot accessor with bounded `OrderedDict` LRU + TTL caching."""

    def __init__(
        self,
        object_store: ObjectStore,
        *,
        container: str = "market",
        ttl_seconds: int = 60,
        max_entries: int = 128,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if ttl_seconds < 0:
            raise ValueError("ttl_seconds must be non-negative.")
        if max_entries <= 0:
            raise ValueError("max_entries must be strictly positive.")

        self.object_store = object_store
        self.container = container
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._clock = clock
        self._lock = asyncio.Lock()
        self._cache: OrderedDict[str, tuple[float, MarketDataSnapshot]] = OrderedDict()

    async def get_latest_snapshot(
        self,
        commodity: str = "Turmeric",
        variety: str = "Finger",
        district: str = "Erode",
    ) -> MarketDataSnapshot:
        """Fetch latest snapshot via bounded LRU+TTL cache; falls back to `UNAVAILABLE`."""
        c = commodity.strip().lower()
        v = variety.strip().lower()
        d = district.strip().lower().replace(" ", "_")
        cache_key = f"{c}:{v}:{d}"
        now = self._clock()

        async with self._lock:
            cached = self._cache.get(cache_key)
            if cached is not None:
                cached_at, snapshot = cached
                if (now - cached_at) < self.ttl_seconds:
                    self._cache.move_to_end(cache_key)
                    return snapshot
                del self._cache[cache_key]

        blob_path = BlobPathBuilder.market_snapshot_latest_path(commodity=c, variety=v, district=d)
        data, _ = await self.object_store.get_json(self.container, blob_path)

        if isinstance(data, dict):
            try:
                snapshot = MarketDataSnapshot.model_validate(data)
            except Exception:
                logger.exception("Failed to validate snapshot at '%s'.", blob_path)
            else:
                async with self._lock:
                    if cache_key in self._cache:
                        self._cache.move_to_end(cache_key)
                    elif len(self._cache) >= self.max_entries:
                        self._cache.popitem(last=False)
                    self._cache[cache_key] = (self._clock(), snapshot)
                return snapshot

        return self._create_unavailable_snapshot(
            commodity=commodity,
            variety=variety,
            district=district,
        )

    async def invalidate_cache(self) -> None:
        """Clear all cached snapshots."""
        async with self._lock:
            self._cache.clear()

    def cache_size(self) -> int:
        """Return current number of cached entries."""
        return len(self._cache)

    @staticmethod
    def _create_unavailable_snapshot(
        *,
        commodity: str,
        variety: str,
        district: str,
    ) -> MarketDataSnapshot:
        return MarketDataSnapshot(
            snapshot_id="snap_unavailable",
            crop=commodity,
            variety=variety,
            district=district,
            observations=(),
            aggregates=MarketAggregates(
                median=Decimal("0"),
                mean=Decimal("0"),
                min=Decimal("0"),
                max=Decimal("0"),
                volatility=0.0,
                trend="STABLE",
            ),
            observation_count=0,
            distinct_date_count=0,
            observed_at="",
            retrieved_at="",
            freshness_status=DataFreshnessState.UNAVAILABLE,
            quality_status="QUARANTINED",
        )
