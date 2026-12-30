"""Unit tests for externalized YAML PolicyConfig loading and word-boundary VarietyTaxonomy."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from src.policy import PolicyLoadError, VarietyTaxonomy, clear_policy_cache, load_policy

POLICY_FILE = Path("config/policies/turmeric_erode_v1.yaml")


def test_load_turmeric_erode_v1_policy() -> None:
    clear_policy_cache()
    policy = load_policy(POLICY_FILE)

    assert policy.policy_id == "turmeric_erode"
    assert policy.policy_version == "1.0.0"
    assert policy.thresholds.sell_ratio == Decimal("0.90")
    assert policy.thresholds.negotiate_ratio == Decimal("0.80")
    assert policy.thresholds.counter_target_ratio == Decimal("0.95")
    assert policy.evidence_gate.freshness_sla_hours == 72
    assert policy.evidence_gate.min_distinct_dates_fresh == 3
    assert policy.evidence_gate.rolling_window_days == 14
    assert policy.session.clarification_ttl_minutes == 15
    assert policy.session.max_turns == 3
    assert set(policy.varieties.keys()) == {"Finger", "Bulb"}


def test_policy_cache_and_missing_file_error(tmp_path: Path) -> None:
    clear_policy_cache()
    p1 = load_policy(POLICY_FILE)
    p2 = load_policy(POLICY_FILE)
    assert p1 is p2

    with pytest.raises(PolicyLoadError, match="not found"):
        load_policy(tmp_path / "missing.yaml")


def test_policy_rejects_invalid_thresholds_and_unit_factors(tmp_path: Path) -> None:
    raw = POLICY_FILE.read_text(encoding="utf-8")

    bad_ratio = tmp_path / "bad_ratio.yaml"
    bad_ratio.write_text(raw.replace('negotiate_ratio: "0.80"', 'negotiate_ratio: "0.95"'), "utf-8")
    with pytest.raises(PolicyLoadError, match="negotiate_ratio"):
        load_policy(bad_ratio)

    bad_factor = tmp_path / "bad_factor.yaml"
    bad_factor.write_text(raw.replace('kg: "100"', 'kg: "-5"'), "utf-8")
    with pytest.raises(PolicyLoadError, match="strictly positive"):
        load_policy(bad_factor)

    bad_yaml = tmp_path / "bad.yaml"
    bad_yaml.write_text(": [unclosed", encoding="utf-8")
    with pytest.raises(PolicyLoadError, match="Invalid YAML"):
        load_policy(bad_yaml)


@pytest.mark.parametrize(
    ("raw_text", "expected"),
    [
        ("finger", "Finger"),
        ("Finger", "Finger"),
        ("virali", "Finger"),
        ("விரலி", "Finger"),
        ("விரலி மஞ்சள்", "Finger"),
        ("நாட்டு", "Finger"),
        ("நாட்டு மஞ்சள்", "Finger"),
        ("nattu", "Finger"),
        ("salem", "Finger"),
        ("erode local", "Finger"),
        ("1st sort", "Finger"),
        ("bulb", "Bulb"),
        ("kizhangu", "Bulb"),
        ("கிழங்கு", "Bulb"),
        ("கிழங்கு மஞ்சள்", "Bulb"),
        ("முட்டை", "Bulb"),
        ("gatta", "Bulb"),
        ("2nd sort", "Bulb"),
        # Phrase containing exact token boundary match
        ("ஈரோடு விரலி மஞ்சள் 14500", "Finger"),
        ("கிராமத்து கிழங்கு விலை", "Bulb"),
    ],
)
def test_taxonomy_exact_and_boundary_matches(raw_text: str, expected: str) -> None:
    taxonomy = VarietyTaxonomy(load_policy(POLICY_FILE))
    assert taxonomy.normalize_variety(raw_text) == expected


@pytest.mark.parametrize(
    "noise",
    [
        "",
        "   ",
        "a",
        "l",
        "b",
        "bullet",
        "fingerprints",
        "locals",
        "salemite",
        "grounded",
        "rajapore",
        "unknown",
    ],
)
def test_taxonomy_anti_collision_no_false_substring_match(noise: str) -> None:
    taxonomy = VarietyTaxonomy(load_policy(POLICY_FILE))
    assert taxonomy.normalize_variety(noise) is None


def test_taxonomy_display_names_and_decimal_unit_conversions() -> None:
    taxonomy = VarietyTaxonomy(load_policy(POLICY_FILE))

    assert taxonomy.display_name("Finger", "ta-IN") == "விரலி மஞ்சள்"
    assert taxonomy.display_name("Bulb", "en-IN") == "Bulb (Kizhangu)"

    # Tamil & English unit aliases
    assert taxonomy.normalize_unit("கிலோ") == "kg"
    assert taxonomy.normalize_unit("மூட்டை") == "bag"
    assert taxonomy.normalize_unit("க்விண்டால்") == "quintal"
    assert taxonomy.normalize_unit("tonnes") == "tonne"
    assert taxonomy.normalize_unit("liters") is None

    # Exact Decimal price conversions to quintal (100 kg)
    assert taxonomy.convert_price_to_canonical(Decimal("140"), "kg") == Decimal("14000.00")
    assert taxonomy.convert_price_to_canonical(Decimal("140"), "கிலோ") == Decimal("14000.00")
    assert taxonomy.convert_price_to_canonical(Decimal("9100"), "bag") == Decimal("14000.00")
    assert taxonomy.convert_price_to_canonical(Decimal("9100"), "மூட்டை") == Decimal("14000.00")
    assert taxonomy.convert_price_to_canonical(Decimal("140000"), "tonne") == Decimal("14000.00")
    assert taxonomy.convert_price_to_canonical(Decimal("14000"), "quintal") == Decimal("14000.00")

    # Quantity conversions to quintal
    assert taxonomy.convert_quantity_to_canonical(Decimal("250"), "kg") == Decimal("2.50")
    assert taxonomy.convert_quantity_to_canonical(Decimal("10"), "bag") == Decimal("6.50")
    assert taxonomy.convert_quantity_to_canonical(Decimal("2"), "tonne") == Decimal("20.00")

    with pytest.raises(ValueError, match="Unsupported unit"):
        taxonomy.convert_price_to_canonical(Decimal("100"), "barrels")
    with pytest.raises(ValueError, match="finite and strictly positive"):
        taxonomy.convert_price_to_canonical(Decimal("NaN"), "kg")
