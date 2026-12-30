"""Hardened market record normalizer using shared `VarietyTaxonomy` and exact `Decimal`."""

from __future__ import annotations

import datetime
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from src.contracts.v1 import MarketObservation
from src.policy import VarietyTaxonomy

_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_DMY_SLASH_RE = re.compile(r"^\d{1,2}/\d{1,2}/\d{4}$")
_DMY_DASH_RE = re.compile(r"^\d{1,2}-\d{1,2}-\d{4}$")
_YMD_SLASH_RE = re.compile(r"^\d{4}/\d{1,2}/\d{1,2}$")


class RecordNormalizationError(Exception):
    """Raised when an individual raw market record fails validation."""


def _get_present(raw: dict[str, Any], *keys: str) -> Any:
    """Return the first value that exists and is not None (never skips falsy `0`!)."""
    for key in keys:
        if key in raw and raw[key] is not None:
            return raw[key]
    return None


def parse_decimal_price(raw_value: Any, *, field_name: str) -> Decimal:
    """Parse a finite positive `Decimal` price, rejecting NaN, Inf, 0, and negatives."""
    if isinstance(raw_value, bool):
        raise RecordNormalizationError(f"Boolean is invalid for {field_name}.")
    text = str(raw_value).strip().replace(",", "")
    if not text:
        raise RecordNormalizationError(f"Empty {field_name}.")
    try:
        val = Decimal(text)
    except InvalidOperation as exc:
        raise RecordNormalizationError(f"Non-numeric {field_name}: '{raw_value}'") from exc

    if not val.is_finite():
        raise RecordNormalizationError(f"Non-finite {field_name}: '{raw_value}'")
    if val <= 0:
        raise RecordNormalizationError(f"Non-positive {field_name}: {val}")
    return val


def build_canonical_fingerprint(
    *,
    source: str,
    state: str,
    district: str,
    market: str,
    commodity: str,
    variety: str,
    grade: str,
    arrival_date: str,
) -> str:
    """Single canonical deduplication key shared by batch dedup and curated merges.

    Intentionally excludes `modal_price` so revised quotes for the same mandi/variety/grade/date
    overwrite the prior entry instead of creating duplicates.
    """
    parts = (source, state, district, market, commodity, variety, grade, arrival_date)
    return ":".join(part.strip().lower() for part in parts)


class MarketRecordNormalizer:
    """Normalizes raw mandi records using injected `VarietyTaxonomy` and strict validation."""

    def __init__(self, taxonomy: VarietyTaxonomy) -> None:
        self.taxonomy = taxonomy

    def normalize_variety(self, raw_variety: str | None) -> str | None:
        """Delegate variety alias resolution to the shared word-boundary taxonomy."""
        return self.taxonomy.normalize_variety(raw_variety)

    @classmethod
    def parse_arrival_date(cls, raw_date: Any) -> str:
        """Parse DD/MM/YYYY, YYYY-MM-DD, DD-MM-YYYY, or YYYY/MM/DD into ISO YYYY-MM-DD."""
        if raw_date is None or not str(raw_date).strip():
            raise RecordNormalizationError("Arrival date is empty.")

        date_str = str(raw_date).strip().split("T", 1)[0]

        if _ISO_DATE_RE.fullmatch(date_str):
            y, m, d = map(int, date_str.split("-"))
        elif _DMY_SLASH_RE.fullmatch(date_str):
            d, m, y = map(int, date_str.split("/"))
        elif _DMY_DASH_RE.fullmatch(date_str):
            d, m, y = map(int, date_str.split("-"))
        elif _YMD_SLASH_RE.fullmatch(date_str):
            y, m, d = map(int, date_str.split("/"))
        else:
            raise RecordNormalizationError(f"Unrecognized date format: '{raw_date}'")

        try:
            parsed = datetime.date(y, m, d)
        except ValueError as exc:
            raise RecordNormalizationError(f"Invalid calendar date ({y}-{m}-{d}): {exc}") from exc

        return parsed.isoformat()

    def generate_fingerprint(self, record: dict[str, Any], *, source: str) -> str:
        """Generate the canonical composite fingerprint for a raw market record."""
        state = str(_get_present(record, "state", "State") or "Tamil Nadu")
        district = str(_get_present(record, "district", "District") or "Erode")
        market = str(_get_present(record, "market", "Market") or district)
        commodity = str(_get_present(record, "commodity", "Commodity") or "Turmeric")
        raw_var = _get_present(record, "variety", "Variety")
        canonical_var = self.normalize_variety(str(raw_var) if raw_var is not None else None)
        if canonical_var is None:
            raise RecordNormalizationError(f"Unrecognized or missing variety: '{raw_var}'")
        grade = str(_get_present(record, "grade", "Grade") or "FAQ")
        date_str = self.parse_arrival_date(
            _get_present(record, "arrival_date", "Arrival_Date", "date")
        )
        return build_canonical_fingerprint(
            source=source,
            state=state,
            district=district,
            market=market,
            commodity=commodity,
            variety=canonical_var,
            grade=grade,
            arrival_date=date_str,
        )

    @staticmethod
    def fingerprint_from_curated_row(row: dict[str, Any]) -> str:
        """Generate the exact same canonical fingerprint from a persisted curated record."""
        return build_canonical_fingerprint(
            source=str(row.get("source") or "DATA_GOV_IN"),
            state=str(row.get("state") or "Tamil Nadu"),
            district=str(row.get("district") or "Erode"),
            market=str(row.get("market") or row.get("district") or "Erode"),
            commodity=str(row.get("commodity") or "Turmeric"),
            variety=str(row.get("variety") or ""),
            grade=str(row.get("grade") or "FAQ"),
            arrival_date=str(row.get("date") or ""),
        )

    def normalize_record(
        self,
        raw: dict[str, Any],
        *,
        source: str = "DATA_GOV_IN",
    ) -> tuple[MarketObservation | None, str | None, str | None]:
        """Validate a raw record -> `(observation, canonical_variety, error_reason)`."""
        try:
            raw_var = _get_present(raw, "variety", "Variety")
            canonical_var = self.normalize_variety(str(raw_var) if raw_var is not None else None)
            if canonical_var is None:
                return None, None, f"Unrecognized or missing variety: '{raw_var}'"

            raw_modal = _get_present(raw, "modal_price", "Modal_Price", "modal")
            if raw_modal is None:
                return None, None, "Missing modal price"
            modal_price = parse_decimal_price(raw_modal, field_name="modal_price")

            min_price: Decimal | None = None
            raw_min = _get_present(raw, "min_price", "Min_Price")
            if raw_min is not None and str(raw_min).strip() != "":
                min_price = parse_decimal_price(raw_min, field_name="min_price")

            max_price: Decimal | None = None
            raw_max = _get_present(raw, "max_price", "Max_Price")
            if raw_max is not None and str(raw_max).strip() != "":
                max_price = parse_decimal_price(raw_max, field_name="max_price")

            if min_price is not None and min_price > modal_price:
                return (
                    None,
                    None,
                    f"min_price ({min_price}) exceeds modal_price ({modal_price})",
                )
            if max_price is not None and max_price < modal_price:
                return (
                    None,
                    None,
                    f"max_price ({max_price}) is below modal_price ({modal_price})",
                )

            date_str = self.parse_arrival_date(
                _get_present(raw, "arrival_date", "Arrival_Date", "date")
            )
            market_name = str(
                _get_present(raw, "market", "Market", "district", "District") or "Erode"
            ).strip()

            obs = MarketObservation(
                date=date_str,
                modal_price=modal_price,
                min_price=min_price,
                max_price=max_price,
                market=market_name,
                source=source,
            )
            return obs, canonical_var, None
        except (RecordNormalizationError, ValueError) as exc:
            return None, None, str(exc)
