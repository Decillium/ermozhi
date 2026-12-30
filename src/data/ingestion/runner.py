"""Async rolling-window market data ingestion runner with outage safety & CLI entrypoint."""

from __future__ import annotations

import asyncio
import datetime
import logging
import sys
import uuid
from decimal import Decimal
from typing import Any

from src.contracts.v1 import MarketDataSnapshot, MarketObservation, PolicyConfig
from src.data.ingestion.adapters import DataGovInAdapter, MarketSourceAdapter
from src.data.ingestion.normalizer import MarketRecordNormalizer, RecordNormalizationError
from src.data.snapshots.publisher import SnapshotPublisher
from src.platform.azure_storage import (
    AsyncAzureBlobStore,
    BlobPathBuilder,
    create_azure_storage_clients,
)
from src.platform.ports import ObjectStore
from src.platform.telemetry import TelemetryManager
from src.policy import VarietyTaxonomy, load_policy
from src.settings import AppSettings, get_settings

logger = logging.getLogger(__name__)


def _months_in_window(start_date: datetime.date, end_date: datetime.date) -> list[tuple[int, int]]:
    """Return sorted `(year, month)` pairs covering `[start_date, end_date]` inclusive."""
    months: list[tuple[int, int]] = []
    year, month = start_date.year, start_date.month
    while (year, month) <= (end_date.year, end_date.month):
        months.append((year, month))
        if month == 12:
            year += 1
            month = 1
        else:
            month += 1
    return months


class IngestionRunner:
    """Async market ingestion pipeline designed for scheduled ACA Job execution.

    Key reliability guarantees:
      1. Preserves last-good `latest.json` snapshot when the source adapter fails.
      2. Merges valid records into monthly `curated/` partitions with a single canonical dedup key.
      3. Rebuilds snapshots from the full rolling curated window (spanning month boundaries).
    """

    def __init__(
        self,
        object_store: ObjectStore,
        adapter: MarketSourceAdapter,
        policy: PolicyConfig,
        *,
        container: str = "market",
    ) -> None:
        self.object_store = object_store
        self.adapter = adapter
        self.policy = policy
        self.container = container
        self.taxonomy = VarietyTaxonomy(policy)
        self.normalizer = MarketRecordNormalizer(self.taxonomy)
        self.publisher = SnapshotPublisher(object_store, policy, container=container)

    async def _load_rolling_curated_observations(
        self,
        *,
        commodity: str,
        state: str,
        district: str,
        ref_date: datetime.date,
    ) -> list[tuple[str, MarketObservation]]:
        window_days = self.policy.evidence_gate.rolling_window_days
        window_start = ref_date - datetime.timedelta(days=max(0, window_days - 1))
        results: list[tuple[str, MarketObservation]] = []

        for year, month in _months_in_window(window_start, ref_date):
            curated_path = BlobPathBuilder.market_curated_path(
                commodity=commodity,
                state=state,
                district=district,
                year=year,
                month=month,
            )
            existing, _ = await self.object_store.get_json(self.container, curated_path)
            if not isinstance(existing, list):
                continue
            for row in existing:
                if not isinstance(row, dict):
                    continue
                date_str = str(row.get("date") or "")
                try:
                    obs_date = datetime.date.fromisoformat(date_str)
                except ValueError:
                    continue
                if obs_date < window_start or obs_date > ref_date:
                    continue
                variety = str(row.get("variety") or "").strip()
                if not variety:
                    continue
                obs = MarketObservation(
                    date=date_str,
                    modal_price=Decimal(str(row["modal_price"])),
                    min_price=(
                        Decimal(str(row["min_price"])) if row.get("min_price") is not None else None
                    ),
                    max_price=(
                        Decimal(str(row["max_price"])) if row.get("max_price") is not None else None
                    ),
                    market=str(row["market"]) if row.get("market") is not None else None,
                    source=str(row.get("source") or "DATA_GOV_IN"),
                )
                results.append((variety, obs))

        return results

    async def run_ingestion(
        self,
        *,
        commodity: str | None = None,
        state: str | None = None,
        district: str | None = None,
        varieties: list[str] | None = None,
        source_name: str = "DATA_GOV_IN",
        raw_records: list[dict[str, Any]] | None = None,
        reference_time: datetime.datetime | None = None,
    ) -> dict[str, Any]:
        """Execute one ingestion cycle. Re-raises fetch failures without touching snapshots."""
        now = reference_time or datetime.datetime.now(datetime.UTC)
        ref_date = now.date()
        batch_id = f"batch_{uuid.uuid4().hex[:8]}"

        crop = commodity or self.policy.scope.crop
        target_state = state or self.policy.scope.state
        target_district = district or self.policy.scope.district
        target_varieties = varieties or list(self.policy.varieties.keys())

        # 1. Fetch raw records (fail-closed: never overwrite last-good snapshot on outage!)
        if raw_records is None:
            try:
                records = await self.adapter.fetch_records(
                    commodity=crop,
                    state=target_state,
                    district=target_district,
                )
            except Exception:
                logger.exception(
                    "Market ingestion fetch failed for %s in %s; preserving last-good snapshots.",
                    crop,
                    target_district,
                )
                raise
        else:
            records = raw_records

        # 2. Persist immutable raw payload
        raw_path = BlobPathBuilder.market_raw_path(source=source_name, dt=now, batch_id=batch_id)
        await self.object_store.put_json(
            self.container,
            raw_path,
            {
                "batch_id": batch_id,
                "source": source_name,
                "commodity": crop,
                "state": target_state,
                "district": target_district,
                "fetched_at": now.isoformat(),
                "record_count": len(records),
                "records": records,
            },
        )

        # 3. Normalize, deduplicate with canonical fingerprint, and quarantine anomalies
        valid_rows: list[dict[str, Any]] = []
        quarantined: list[dict[str, Any]] = []
        seen_fps: set[str] = set()
        dedup_count = 0

        for raw_rec in records:
            try:
                fp = self.normalizer.generate_fingerprint(raw_rec, source=source_name)
            except RecordNormalizationError as exc:
                quarantined.append({"record": raw_rec, "reason": str(exc)})
                continue

            if fp in seen_fps:
                dedup_count += 1
                continue
            seen_fps.add(fp)

            obs, canonical_variety, error = self.normalizer.normalize_record(
                raw_rec, source=source_name
            )
            if error is not None or obs is None or canonical_variety is None:
                quarantined.append({"record": raw_rec, "reason": error or "Normalization failed"})
                continue

            grade = str(raw_rec.get("grade") or raw_rec.get("Grade") or "FAQ").strip()
            row_dict = obs.model_dump(mode="json")
            row_dict["variety"] = canonical_variety
            row_dict["grade"] = grade
            row_dict["state"] = str(raw_rec.get("state") or raw_rec.get("State") or target_state)
            row_dict["district"] = str(
                raw_rec.get("district") or raw_rec.get("District") or target_district
            )
            row_dict["commodity"] = str(
                raw_rec.get("commodity") or raw_rec.get("Commodity") or crop
            )
            valid_rows.append(row_dict)

        quarantine_path: str | None = None
        if quarantined:
            quarantine_path = BlobPathBuilder.market_quarantine_path(batch_id)
            await self.object_store.put_json(
                self.container,
                quarantine_path,
                {
                    "batch_id": batch_id,
                    "quarantined_at": now.isoformat(),
                    "commodity": crop,
                    "state": target_state,
                    "district": target_district,
                    "quarantined_count": len(quarantined),
                    "items": quarantined,
                },
            )

        # 4. Merge into curated monthly partitions using the EXACT same canonical fingerprint
        monthly_groups: dict[tuple[int, int], list[dict[str, Any]]] = {}
        for row in valid_rows:
            obs_dt = datetime.date.fromisoformat(str(row["date"]))
            monthly_groups.setdefault((obs_dt.year, obs_dt.month), []).append(row)

        for (year, month), new_rows in monthly_groups.items():
            curated_path = BlobPathBuilder.market_curated_path(
                commodity=crop,
                state=target_state,
                district=target_district,
                year=year,
                month=month,
            )
            existing, _ = await self.object_store.get_json(self.container, curated_path)
            existing_rows = existing if isinstance(existing, list) else []

            merged: dict[str, dict[str, Any]] = {}
            for row in existing_rows:
                if isinstance(row, dict):
                    merged[self.normalizer.fingerprint_from_curated_row(row)] = row
            for row in new_rows:
                # Revised quote for same fingerprint cleanly overwrites prior value
                merged[self.normalizer.fingerprint_from_curated_row(row)] = row

            await self.object_store.put_json(self.container, curated_path, list(merged.values()))

        # 5. Rebuild snapshots from full rolling curated window (never batch-only!)
        rolling_obs = await self._load_rolling_curated_observations(
            commodity=crop,
            state=target_state,
            district=target_district,
            ref_date=ref_date,
        )

        published_snapshots: dict[str, MarketDataSnapshot] = {}
        for target_var in target_varieties:
            var_obs = [obs for var, obs in rolling_obs if var.lower() == target_var.lower()]
            # Preserve existing last-good snapshot when rolling window has no rows for a variety
            if not var_obs:
                latest_path = BlobPathBuilder.market_snapshot_latest_path(
                    commodity=crop, variety=target_var, district=target_district
                )
                if await self.object_store.exists(self.container, latest_path):
                    logger.warning(
                        "No rolling observations for %s/%s/%s; preserving existing snapshot.",
                        crop,
                        target_var,
                        target_district,
                    )
                    continue

            snapshot = self.publisher.build_snapshot(
                commodity=crop,
                variety=target_var,
                district=target_district,
                observations=var_obs,
                reference_time=now,
            )
            await self.publisher.publish(snapshot, batch_id=batch_id, reference_time=now)
            published_snapshots[target_var] = snapshot

        return {
            "batch_id": batch_id,
            "raw_count": len(records),
            "valid_count": len(valid_rows),
            "deduplicated_count": dedup_count,
            "quarantined_count": len(quarantined),
            "raw_path": raw_path,
            "quarantine_path": quarantine_path,
            "published_varieties": list(published_snapshots.keys()),
            "snapshots": published_snapshots,
        }


async def _run_cli(settings: AppSettings) -> dict[str, Any]:
    policy = load_policy(settings.policy_path)
    clients = create_azure_storage_clients(settings)
    try:
        blob_store = AsyncAzureBlobStore(
            clients.blob_service,
            containers=(settings.blob_container_market, settings.blob_container_audit),
        )
        adapter = DataGovInAdapter(
            api_key=settings.data_gov_in_api_key,
            resource_id=policy.scope.source_resource_id,
        )
        runner = IngestionRunner(
            object_store=blob_store,
            adapter=adapter,
            policy=policy,
            container=settings.blob_container_market,
        )
        return await runner.run_ingestion()
    finally:
        await clients.close()


def main() -> int:
    settings = get_settings()
    TelemetryManager.configure_logging(
        settings.log_level,
        json_logs=(settings.app_env == "production"),
    )
    try:
        summary = asyncio.run(_run_cli(settings))
        logger.info(
            "Market ingestion complete: batch=%s valid=%d quarantined=%d varieties=%s",
            summary["batch_id"],
            summary["valid_count"],
            summary["quarantined_count"],
            summary["published_varieties"],
        )
        return 0
    except Exception:
        logger.exception("Market ingestion job failed.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
