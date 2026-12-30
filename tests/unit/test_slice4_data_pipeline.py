"""Unit tests for async DataGovInAdapter, normalizer, rolling snapshots, and LRU reader."""

from __future__ import annotations

import datetime
import email.utils
import random
from decimal import Decimal
from pathlib import Path
from typing import Any

import httpx
import pytest
import respx

from src.contracts.v1 import DataFreshnessState, MarketObservation
from src.data.ingestion import (
    DataGovInAdapter,
    IngestionAdapterError,
    IngestionRunner,
    MarketRecordNormalizer,
    parse_retry_after,
)
from src.data.reader import MarketSnapshotReader
from src.data.snapshots import SnapshotPublisher
from src.platform.memory_storage import InMemoryObjectStore
from src.policy import VarietyTaxonomy, load_policy

POLICY_PATH = Path("config/policies/turmeric_erode_v1.yaml")


def _raw_record(
    *,
    date_str: str,
    modal: str = "14000",
    variety: str = "Finger",
    market: str = "Erode",
    min_p: str = "13800",
    max_p: str = "14500",
) -> dict[str, Any]:
    return {
        "State": "Tamil Nadu",
        "District": "Erode",
        "Market": market,
        "Commodity": "Turmeric",
        "Variety": variety,
        "Grade": "FAQ",
        "Arrival_Date": date_str,
        "Min_Price": min_p,
        "Max_Price": max_p,
        "Modal_Price": modal,
    }


def test_normalizer_rejects_nan_inf_zero_bad_ranges_and_short_noise() -> None:
    policy = load_policy(POLICY_PATH)
    norm = MarketRecordNormalizer(VarietyTaxonomy(policy))

    for bad_modal in ("NaN", "Infinity", "0", "-100", "abc", 0):
        obs, var, err = norm.normalize_record(
            {"Variety": "Finger", "Arrival_Date": "2026-12-20", "Modal_Price": bad_modal}
        )
        assert obs is None and var is None and err is not None

    # min_price > modal_price rejected
    obs, _, err = norm.normalize_record(_raw_record(date_str="2026-12-20", min_p="15000"))
    assert obs is None and err is not None and "min_price" in err

    # max_price < modal_price rejected
    obs, _, err = norm.normalize_record(_raw_record(date_str="2026-12-20", max_p="13000"))
    assert obs is None and err is not None and "max_price" in err

    # Substring false positives rejected
    for noise in ("a", "l", "bullet", "fingerprints", "locals"):
        obs, _, err = norm.normalize_record(_raw_record(date_str="2026-12-20", variety=noise))
        assert obs is None and err is not None

    # Unified fingerprint ignores modal_price so revised quotes deduplicate cleanly
    fp_old = norm.generate_fingerprint(
        _raw_record(date_str="2026-12-20", modal="14000"), source="DATA_GOV_IN"
    )
    fp_revised = norm.generate_fingerprint(
        _raw_record(date_str="20/12/2026", modal="14300", variety="Virali"), source="DATA_GOV_IN"
    )
    assert fp_old == fp_revised


def test_parse_retry_after_numeric_and_http_date() -> None:
    assert parse_retry_after("3") == 3.0
    assert parse_retry_after("0.5") == 0.5
    assert parse_retry_after("garbage") is None

    future_dt = datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=5)
    http_date = email.utils.format_datetime(future_dt, usegmt=True)
    parsed = parse_retry_after(http_date)
    assert parsed is not None and 0.0 <= parsed <= 6.0


@respx.mock
async def test_data_gov_in_adapter_retries_with_jitter_and_retry_after() -> None:
    sleeps: list[float] = []

    async def _fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    url = f"https://api.data.gov.in/resource/{DataGovInAdapter.DEFAULT_RESOURCE_ID}"
    future_http_date = email.utils.format_datetime(
        datetime.datetime.now(datetime.UTC) + datetime.timedelta(seconds=4),
        usegmt=True,
    )
    route = respx.get(url).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(503, headers={"Retry-After": future_http_date}),
            httpx.Response(200, json={"records": [_raw_record(date_str="2026-12-24")]}),
        ]
    )

    async with httpx.AsyncClient() as client:
        adapter = DataGovInAdapter(
            api_key="test_key",
            http_client=client,
            max_retries=3,
            sleep_fn=_fake_sleep,
            rng=random.Random(42),  # noqa: S311
        )
        records = await adapter.fetch_records(
            commodity="Turmeric", state="Tamil Nadu", district="Erode"
        )

    assert len(records) == 1
    assert route.call_count == 3
    assert len(sleeps) == 2
    assert sleeps[0] == 2.0
    assert 0.0 <= sleeps[1] <= 5.0


@respx.mock
async def test_data_gov_in_adapter_missing_key_fails_closed() -> None:
    adapter = DataGovInAdapter(api_key="")
    with pytest.raises(IngestionAdapterError, match="DATA_GOV_IN_API_KEY"):
        await adapter.fetch_records()


async def test_snapshot_publisher_future_date_guard_and_versioned_first_order() -> None:
    policy = load_policy(POLICY_PATH)
    write_order: list[str] = []

    class _TrackingStore(InMemoryObjectStore):
        async def put_json(
            self,
            container: str,
            path: str,
            data: Any,
            *,
            if_match: str | None = None,
        ) -> str:
            write_order.append(path)
            return await super().put_json(container, path, data, if_match=if_match)

    store = _TrackingStore()
    publisher = SnapshotPublisher(store, policy)
    ref_time = datetime.datetime(2026, 12, 24, 6, 0, tzinfo=datetime.UTC)

    # Future observation must be quarantined
    future_snap = publisher.build_snapshot(
        commodity="Turmeric",
        variety="Finger",
        district="Erode",
        observations=[
            MarketObservation(date="2026-12-30", modal_price=Decimal("15000")),
            MarketObservation(date="2026-12-23", modal_price=Decimal("14000")),
            MarketObservation(date="2026-12-22", modal_price=Decimal("13900")),
        ],
        reference_time=ref_time,
    )
    assert future_snap.quality_status == "QUARANTINED"
    assert future_snap.freshness_status == DataFreshnessState.INSUFFICIENT

    # Valid publish must write versioned immutable blob BEFORE latest.json
    paths = await publisher.publish(future_snap, batch_id="b1", reference_time=ref_time)
    assert write_order[0] == paths["versioned"]
    assert write_order[1] == paths["latest"]


async def test_ingestion_runner_rolling_month_boundary_and_outage_safety() -> None:
    policy = load_policy(POLICY_PATH)
    store = InMemoryObjectStore()

    class _StaticAdapter:
        def __init__(self, should_fail: bool = False) -> None:
            self.should_fail = should_fail

        async def fetch_records(
            self,
            *,
            commodity: str,
            state: str,
            district: str,
            limit: int = 100,
            offset: int = 0,
        ) -> list[dict[str, Any]]:
            if self.should_fail:
                raise IngestionAdapterError("HTTP 500 upstream outage")
            return [_raw_record(date_str="2026-12-02", modal="14200")]

    # Day 1 batch (late November) seeds 2 prior curated dates
    runner = IngestionRunner(store, _StaticAdapter(), policy)
    await runner.run_ingestion(
        raw_records=[
            _raw_record(date_str="2026-11-29", modal="13900"),
            _raw_record(date_str="2026-11-30", modal="14000"),
        ],
        varieties=["Finger"],
        reference_time=datetime.datetime(2026, 11, 30, 8, 0, tzinfo=datetime.UTC),
    )

    # Day 2 batch (early December) has ONLY 1 date, but rolling window merges Nov 29 + 30 -> FRESH!
    summary = await runner.run_ingestion(
        varieties=["Finger"],
        reference_time=datetime.datetime(2026, 12, 2, 8, 0, tzinfo=datetime.UTC),
    )
    snap = summary["snapshots"]["Finger"]
    assert snap.distinct_date_count == 3
    assert snap.freshness_status == DataFreshnessState.FRESH

    # Simulate upstream outage: MUST raise and preserve last-good latest.json
    failing_runner = IngestionRunner(store, _StaticAdapter(should_fail=True), policy)
    with pytest.raises(IngestionAdapterError, match="HTTP 500"):
        await failing_runner.run_ingestion(
            varieties=["Finger"],
            reference_time=datetime.datetime(2026, 12, 3, 8, 0, tzinfo=datetime.UTC),
        )

    reader = MarketSnapshotReader(store)
    preserved = await reader.get_latest_snapshot("Turmeric", "Finger", "Erode")
    assert preserved.freshness_status == DataFreshnessState.FRESH
    assert preserved.snapshot_id == snap.snapshot_id


async def test_snapshot_reader_bounded_lru_and_ttl_expiry() -> None:
    policy = load_policy(POLICY_PATH)
    store = InMemoryObjectStore()
    publisher = SnapshotPublisher(store, policy)
    ref = datetime.datetime(2026, 12, 24, 6, 0, tzinfo=datetime.UTC)

    for district in ("Erode", "Salem", "Namakkal"):
        snap = publisher.build_snapshot(
            commodity="Turmeric",
            variety="Finger",
            district=district,
            observations=[MarketObservation(date="2026-12-24", modal_price=Decimal("14000"))],
            reference_time=ref,
        )
        await publisher.publish(snap, batch_id=district.lower(), reference_time=ref)

    fake_now = [10.0]
    reader = MarketSnapshotReader(
        store,
        ttl_seconds=60,
        max_entries=2,
        clock=lambda: fake_now[0],
    )
    await reader.get_latest_snapshot("Turmeric", "Finger", "Erode")
    await reader.get_latest_snapshot("Turmeric", "Finger", "Salem")
    assert reader.cache_size() == 2

    # Adding 3rd entry evicts oldest (Erode)
    await reader.get_latest_snapshot("Turmeric", "Finger", "Namakkal")
    assert reader.cache_size() == 2

    # Missing snapshot returns canonical UNAVAILABLE
    missing = await reader.get_latest_snapshot("Cardamom", "Small", "Idukki")
    assert missing.freshness_status == DataFreshnessState.UNAVAILABLE
    assert missing.aggregates.median == Decimal("0")

    # Advancing clock past TTL reloads cleanly
    fake_now[0] += 120.0
    reloaded = await reader.get_latest_snapshot("Turmeric", "Finger", "Salem")
    assert reloaded.district == "Salem"
