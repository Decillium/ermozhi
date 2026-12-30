"""Policy-driven snapshot builder and versioned-first async Blob publisher."""

from __future__ import annotations

import datetime
import logging
import statistics
import uuid
from decimal import ROUND_HALF_UP, Decimal

from src.contracts.v1 import (
    DataFreshnessState,
    MarketAggregates,
    MarketDataSnapshot,
    MarketObservation,
    PolicyConfig,
)
from src.platform.azure_storage import BlobPathBuilder
from src.platform.ports import ObjectStore

logger = logging.getLogger(__name__)

_PRICE_QUANTUM = Decimal("0.01")


class SnapshotPublisher:
    """Computes Decimal market aggregates, enforces freshness SLAs, and publishes atomically.

    Publishes the **immutable versioned snapshot FIRST**, then updates the `latest.json`
    pointer so readers never observe a pointer without its corresponding immutable artifact.
    """

    def __init__(
        self,
        object_store: ObjectStore,
        policy: PolicyConfig,
        *,
        container: str = "market",
    ) -> None:
        self.object_store = object_store
        self.policy = policy
        self.container = container

    def build_snapshot(
        self,
        *,
        commodity: str,
        variety: str,
        district: str,
        observations: list[MarketObservation],
        snapshot_id: str | None = None,
        reference_time: datetime.datetime | None = None,
    ) -> MarketDataSnapshot:
        """Build a canonical immutable `MarketDataSnapshot` from normalized observations."""
        now = reference_time or datetime.datetime.now(datetime.UTC)
        ref_date = now.date()
        snap_id = snapshot_id or f"snap_{uuid.uuid4().hex[:12]}"
        gate = self.policy.evidence_gate

        valid_obs = [obs for obs in observations if obs.modal_price > 0]
        valid_obs.sort(key=lambda o: o.date, reverse=True)

        if not valid_obs:
            return MarketDataSnapshot(
                snapshot_id=snap_id,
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
                retrieved_at=now.isoformat(),
                freshness_status=DataFreshnessState.UNAVAILABLE,
                quality_status="QUARANTINED",
            )

        # Reject/quarantine future-dated observations (never let future dates bypass freshness)
        future_obs = [obs for obs in valid_obs if datetime.date.fromisoformat(obs.date) > ref_date]
        prices_dec = [obs.modal_price for obs in valid_obs]
        prices_float = [float(p) for p in prices_dec]
        unique_dates = sorted({obs.date for obs in valid_obs}, reverse=True)
        distinct_date_count = len(unique_dates)

        med_price = Decimal(str(statistics.median(prices_dec))).quantize(
            _PRICE_QUANTUM, rounding=ROUND_HALF_UP
        )
        mean_float = statistics.mean(prices_float)
        mean_price = Decimal(str(mean_float)).quantize(_PRICE_QUANTUM, rounding=ROUND_HALF_UP)
        stdev_float = statistics.stdev(prices_float) if len(prices_float) > 1 else 0.0
        volatility = round((stdev_float / mean_float) * 100.0, 2) if mean_float > 0 else 0.0

        trend = "STABLE"
        if distinct_date_count >= gate.min_distinct_dates_fresh:
            mid = len(unique_dates) // 2
            recent_dates = set(unique_dates[:mid])
            older_dates = set(unique_dates[mid:])
            recent_prices = [o.modal_price for o in valid_obs if o.date in recent_dates]
            older_prices = [o.modal_price for o in valid_obs if o.date in older_dates]
            if recent_prices and older_prices:
                rec_med = Decimal(str(statistics.median(recent_prices)))
                old_med = Decimal(str(statistics.median(older_prices)))
                if old_med > 0:
                    pct_change = ((rec_med - old_med) / old_med) * Decimal("100")
                    if pct_change >= Decimal("2"):
                        trend = "RISING"
                    elif pct_change <= Decimal("-2"):
                        trend = "FALLING"

        aggregates = MarketAggregates(
            median=med_price,
            mean=mean_price,
            min=min(prices_dec).quantize(_PRICE_QUANTUM, rounding=ROUND_HALF_UP),
            max=max(prices_dec).quantize(_PRICE_QUANTUM, rounding=ROUND_HALF_UP),
            volatility=volatility,
            trend=trend,
        )

        latest_date = datetime.date.fromisoformat(unique_dates[0])
        if future_obs or latest_date > ref_date:
            logger.warning(
                "Detected future-dated observation(s) (latest=%s > ref=%s); quarantining snapshot.",
                latest_date.isoformat(),
                ref_date.isoformat(),
            )
            return MarketDataSnapshot(
                snapshot_id=snap_id,
                crop=commodity,
                variety=variety,
                district=district,
                observations=tuple(valid_obs),
                aggregates=aggregates,
                observation_count=len(valid_obs),
                distinct_date_count=distinct_date_count,
                observed_at=latest_date.isoformat(),
                retrieved_at=now.isoformat(),
                freshness_status=DataFreshnessState.INSUFFICIENT,
                quality_status="QUARANTINED",
            )

        age_hours = (ref_date - latest_date).days * 24
        if age_hours > gate.freshness_sla_hours:
            freshness = DataFreshnessState.STALE
        elif distinct_date_count < gate.min_distinct_dates_fresh:
            freshness = DataFreshnessState.INSUFFICIENT
        else:
            freshness = DataFreshnessState.FRESH

        return MarketDataSnapshot(
            snapshot_id=snap_id,
            crop=commodity,
            variety=variety,
            district=district,
            observations=tuple(valid_obs),
            aggregates=aggregates,
            observation_count=len(valid_obs),
            distinct_date_count=distinct_date_count,
            observed_at=latest_date.isoformat(),
            retrieved_at=now.isoformat(),
            freshness_status=freshness,
            quality_status="APPROVED",
        )

    async def publish(
        self,
        snapshot: MarketDataSnapshot,
        *,
        batch_id: str | None = None,
        reference_time: datetime.datetime | None = None,
    ) -> dict[str, str]:
        """Publish immutable versioned blob FIRST, then update `latest.json` pointer."""
        bid = batch_id or uuid.uuid4().hex[:8]
        ts = (reference_time or datetime.datetime.now(datetime.UTC)).strftime("%Y%m%dT%H%M%SZ")

        versioned_path = BlobPathBuilder.market_snapshot_versioned_path(
            commodity=snapshot.crop,
            variety=snapshot.variety,
            district=snapshot.district,
            timestamp_str=ts,
            batch_id=bid,
        )
        latest_path = BlobPathBuilder.market_snapshot_latest_path(
            commodity=snapshot.crop,
            variety=snapshot.variety,
            district=snapshot.district,
        )

        payload = snapshot.model_dump(mode="json")

        # 1. Immutable versioned snapshot first
        await self.object_store.put_json(self.container, versioned_path, payload)
        # 2. Update latest pointer only after versioned artifact succeeds
        await self.object_store.put_json(self.container, latest_path, payload)

        logger.info(
            "Published snapshot %s (versioned=%s, latest=%s)",
            snapshot.snapshot_id,
            versioned_path,
            latest_path,
        )
        return {"versioned": versioned_path, "latest": latest_path}
