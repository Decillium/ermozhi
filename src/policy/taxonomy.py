"""Shared word-boundary variety normalizer and Decimal unit converter driven by PolicyConfig."""

from __future__ import annotations

import re
import unicodedata
from decimal import ROUND_HALF_UP, Decimal

from src.contracts.v1.policy import PolicyConfig

_WHITESPACE_REGEX: re.Pattern[str] = re.compile(r"\s+")
# Boundary characters safe for both ASCII and Tamil Unicode scripts (where vowel signs are `Mc`)
_BOUNDARY_LEFT = r"(?:^|(?<=[\s,;:.!?()\[\]{}\"'₹/\-]))"
_BOUNDARY_RIGHT = r"(?:$|(?=[\s,;:.!?()\[\]{}\"'₹/\-]))"
_MONEY_QUANTUM = Decimal("0.01")


def _normalize_text(raw: str) -> str:
    """NFKC-normalize, lowercase, and collapse internal whitespace."""
    return _WHITESPACE_REGEX.sub(" ", unicodedata.normalize("NFKC", raw)).strip().lower()


class VarietyTaxonomy:
    """Single source of truth for crop variety normalization and unit conversions.

    Matching strategy (eliminates substring collisions like `'a'` matching `'local'`):
      1. NFKC normalize + lowercase + collapse whitespace.
      2. O(1) exact dictionary lookup.
      3. Pre-compiled boundary-aware regex fallback (longest synonyms first).
    """

    def __init__(self, policy: PolicyConfig) -> None:
        self._policy = policy
        self._exact_varieties: dict[str, str] = {}
        synonym_pairs: list[tuple[str, str]] = []

        for canonical_name, variety_cfg in policy.varieties.items():
            canon_norm = _normalize_text(canonical_name)
            self._exact_varieties[canon_norm] = canonical_name
            for synonym in variety_cfg.synonyms:
                syn_norm = _normalize_text(synonym)
                if syn_norm:
                    self._exact_varieties[syn_norm] = canonical_name
                    synonym_pairs.append((syn_norm, canonical_name))

        # Sort longest synonyms first so multi-word phrases win over single tokens
        synonym_pairs.sort(key=lambda pair: len(pair[0]), reverse=True)
        self._boundary_patterns: tuple[tuple[re.Pattern[str], str], ...] = tuple(
            (
                re.compile(rf"{_BOUNDARY_LEFT}{re.escape(syn)}{_BOUNDARY_RIGHT}"),
                canonical_name,
            )
            for syn, canonical_name in synonym_pairs
        )

        # Build unit alias table (canonical keys always map to themselves)
        self._unit_aliases: dict[str, str] = {}
        for unit_key in policy.units.price_to_canonical_factor:
            self._unit_aliases[_normalize_text(unit_key)] = unit_key
        for alias, target in policy.units.aliases.items():
            self._unit_aliases[_normalize_text(alias)] = target.strip().lower()

    @property
    def canonical_unit(self) -> str:
        """Return the policy's canonical unit (e.g. `'quintal'`)."""
        return self._policy.units.canonical_unit.strip().lower()

    def normalize_variety(self, raw_variety: str | None) -> str | None:
        """Map a raw variety string or short phrase to its canonical name, or None."""
        if not raw_variety:
            return None
        clean = _normalize_text(raw_variety)
        if not clean:
            return None

        # 1. O(1) exact lookup
        exact = self._exact_varieties.get(clean)
        if exact is not None:
            return exact

        # 2. Boundary-aware regex fallback (prevents `'bullet'` -> Bulb, `'locals'` -> Finger)
        for pattern, canonical in self._boundary_patterns:
            if pattern.search(clean):
                return canonical

        return None

    def display_name(self, canonical_variety: str, locale: str = "ta-IN") -> str:
        """Return localized display name for a canonical variety."""
        cfg = self._policy.varieties.get(canonical_variety)
        if cfg is None:
            return canonical_variety
        return cfg.display_name_ta if locale.lower().startswith("ta") else cfg.display_name_en

    def normalize_unit(self, raw_unit: str | None) -> str | None:
        """Normalize an English/Tamil unit string or alias to a configured policy unit key."""
        if not raw_unit:
            return None
        clean = _normalize_text(raw_unit)
        return self._unit_aliases.get(clean)

    def convert_price_to_canonical(self, price: Decimal, unit: str) -> Decimal:
        """Convert a per-unit price into the canonical unit price using exact Decimal math."""
        if not price.is_finite() or price <= 0:
            raise ValueError(f"Price must be finite and strictly positive, got: {price}")
        normalized = self.normalize_unit(unit)
        if normalized is None:
            raise ValueError(f"Unsupported unit for price conversion: '{unit}'")
        factor = self._policy.units.price_to_canonical_factor[normalized]
        return (price * factor).quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)

    def convert_quantity_to_canonical(self, quantity: Decimal, unit: str) -> Decimal:
        """Convert a commodity quantity into the canonical unit using exact Decimal math."""
        if not quantity.is_finite() or quantity <= 0:
            raise ValueError(f"Quantity must be finite and strictly positive, got: {quantity}")
        normalized = self.normalize_unit(unit)
        if normalized is None:
            raise ValueError(f"Unsupported unit for quantity conversion: '{unit}'")
        factor = self._policy.units.quantity_to_canonical_factor[normalized]
        return (quantity * factor).quantize(_MONEY_QUANTUM, rounding=ROUND_HALF_UP)
