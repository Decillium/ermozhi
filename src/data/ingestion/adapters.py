"""Async market data source adapters using shared `httpx.AsyncClient` and full jitter."""

from __future__ import annotations

import asyncio
import email.utils
import logging
import random
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

import httpx

logger = logging.getLogger(__name__)


class IngestionAdapterError(Exception):
    """Raised when an external market data source fetch fails."""


@runtime_checkable
class MarketSourceAdapter(Protocol):
    """Async source adapter contract for fetching raw mandi observations."""

    async def fetch_records(
        self,
        *,
        commodity: str,
        state: str,
        district: str,
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]: ...


def parse_retry_after(header_value: str | None) -> float | None:
    """Parse HTTP `Retry-After` header supporting numeric seconds or HTTP-date."""
    if not header_value or not header_value.strip():
        return None
    raw = header_value.strip()
    try:
        seconds = float(raw)
        return max(0.0, seconds)
    except ValueError:
        pass

    try:
        target_dt = email.utils.parsedate_to_datetime(raw)
        if target_dt.tzinfo is None:
            target_dt = target_dt.replace(tzinfo=UTC)
        delta = (target_dt - datetime.now(UTC)).total_seconds()
        return max(0.0, delta)
    except (TypeError, ValueError, IndexError):
        return None


class DataGovInAdapter:
    """Async client for India's Open Government Data Platform (data.gov.in)."""

    DEFAULT_RESOURCE_ID = "35985678-0d79-46b4-9ed6-6f13308a1d24"

    def __init__(
        self,
        *,
        api_key: str,
        resource_id: str = DEFAULT_RESOURCE_ID,
        http_client: httpx.AsyncClient | None = None,
        timeout_seconds: float = 10.0,
        max_retries: int = 3,
        base_backoff_seconds: float = 0.5,
        max_backoff_seconds: float = 15.0,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rng: random.Random | None = None,
    ) -> None:
        self.api_key = api_key.strip()
        self.resource_id = resource_id.strip() or self.DEFAULT_RESOURCE_ID
        self.base_url = f"https://api.data.gov.in/resource/{self.resource_id}"
        self._http_client = http_client
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.base_backoff_seconds = base_backoff_seconds
        self.max_backoff_seconds = max_backoff_seconds
        self._sleep = sleep_fn
        self._rng = rng or random.Random()  # noqa: S311

    def _compute_backoff(self, attempt: int, retry_after_header: str | None = None) -> float:
        parsed_ra = parse_retry_after(retry_after_header)
        if parsed_ra is not None:
            return min(parsed_ra, self.max_backoff_seconds)
        cap = min(
            self.max_backoff_seconds,
            self.base_backoff_seconds * (2 ** (attempt - 1)),
        )
        return self._rng.uniform(0.0, cap)

    async def fetch_records(
        self,
        *,
        commodity: str = "Turmeric",
        state: str = "Tamil Nadu",
        district: str = "Erode",
        limit: int = 100,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        """Fetch raw market records with retries, full jitter, and HTTP-date Retry-After."""
        if not self.api_key:
            raise IngestionAdapterError("DATA_GOV_IN_API_KEY is not configured; fail-closed.")

        params: dict[str, str | int] = {
            "api-key": self.api_key,
            "format": "json",
            "limit": limit,
            "offset": offset,
            "filters[State]": state,
            "filters[District]": district,
            "filters[Commodity]": commodity,
            "sort[Arrival_Date]": "desc",
        }

        owns_client = self._http_client is None
        client = self._http_client or httpx.AsyncClient(timeout=self.timeout_seconds)
        last_error: str | None = None

        try:
            for attempt in range(1, self.max_retries + 1):
                try:
                    logger.info(
                        "Querying data.gov.in (attempt %d/%d) for %s in %s",
                        attempt,
                        self.max_retries,
                        commodity,
                        district,
                    )
                    resp = await client.get(
                        self.base_url,
                        params=params,
                        timeout=self.timeout_seconds,
                    )

                    if resp.status_code == 200:
                        data = resp.json()
                        records = data.get("records", [])
                        if not isinstance(records, list):
                            raise IngestionAdapterError(
                                "Unexpected data.gov.in response: 'records' is not a list."
                            )
                        return [dict(r) for r in records if isinstance(r, dict)]

                    if resp.status_code in {429, 500, 502, 503, 504}:
                        last_error = f"HTTP {resp.status_code}"
                        if attempt >= self.max_retries:
                            break
                        delay = self._compute_backoff(attempt, resp.headers.get("Retry-After"))
                        logger.warning(
                            "data.gov.in returned %s; retrying in %.2fs",
                            last_error,
                            delay,
                        )
                        await self._sleep(delay)
                        continue

                    raise IngestionAdapterError(
                        f"data.gov.in returned non-retryable HTTP {resp.status_code}."
                    )

                except httpx.RequestError as exc:
                    last_error = type(exc).__name__
                    if attempt >= self.max_retries:
                        break
                    delay = self._compute_backoff(attempt)
                    logger.warning(
                        "Network error querying data.gov.in (%s); retrying in %.2fs",
                        last_error,
                        delay,
                    )
                    await self._sleep(delay)
        finally:
            if owns_client:
                await client.aclose()

        raise IngestionAdapterError(
            f"Failed to fetch data from data.gov.in after {self.max_retries} attempts "
            f"({last_error})."
        )
