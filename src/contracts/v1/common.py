"""Shared canonical value objects for Ermozhi v1 contracts."""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

# Meta BSUID format: 2-letter ISO country code + dot + 1..128 alphanumeric chars
BSUID_PATTERN: re.Pattern[str] = re.compile(r"^[A-Z]{2}\.[A-Za-z0-9]{1,128}$")
# E.164 digits without leading '+' (7..15 digits, cannot start with 0)
E164_DIGITS_PATTERN: re.Pattern[str] = re.compile(r"^[1-9]\d{6,14}$")

ALLOWED_UNITS: frozenset[str] = frozenset({"quintal", "kg", "kilogram", "tonne", "ton", "bag"})


class DeliveryTarget(BaseModel):
    """Ephemeral outbound delivery target (Meta 2026 BSUID or E.164 phone)."""

    model_config = ConfigDict(frozen=True)

    kind: Literal["bsuid", "phone"]
    value: str

    @field_validator("value")
    @classmethod
    def strip_value(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("Delivery target value must not be empty.")
        return cleaned

    @model_validator(mode="after")
    def validate_format(self) -> DeliveryTarget:
        if self.kind == "bsuid":
            if not BSUID_PATTERN.fullmatch(self.value):
                raise ValueError(
                    f"Invalid Meta BSUID format '{self.value}'. Expected {BSUID_PATTERN.pattern}."
                )
        elif not E164_DIGITS_PATTERN.fullmatch(self.value):
            raise ValueError(
                f"Invalid E.164 phone digits '{self.value}'. "
                f"Expected {E164_DIGITS_PATTERN.pattern}."
            )
        return self


class EncryptedDeliveryTarget(BaseModel):
    """AES-256-GCM encrypted queue payload envelope supporting keyring rotation."""

    model_config = ConfigDict(frozen=True)

    key_id: str = Field(..., min_length=1)
    alg: Literal["AES-256-GCM"] = "AES-256-GCM"
    nonce_b64: str = Field(..., min_length=1)
    ciphertext_b64: str = Field(..., min_length=1)


class Money(BaseModel):
    """Exact decimal monetary amount with currency and quantity unit."""

    model_config = ConfigDict(frozen=True)

    value: Decimal = Field(..., description="Strictly positive finite monetary value")
    currency: str = Field(default="INR", description="ISO 4217 currency code")
    unit: str = Field(default="quintal", description="Unit of measurement")

    @field_validator("value")
    @classmethod
    def validate_positive_finite(cls, v: Decimal) -> Decimal:
        if not v.is_finite():
            raise ValueError(f"Monetary value must be finite, got: {v}")
        if v <= 0:
            raise ValueError(f"Monetary value must be strictly positive, got: {v}")
        return v

    @field_validator("currency")
    @classmethod
    def normalize_currency(cls, v: str) -> str:
        cleaned = v.strip().upper()
        if not cleaned:
            raise ValueError("Currency code must not be empty.")
        return cleaned

    @field_validator("unit")
    @classmethod
    def validate_unit(cls, v: str) -> str:
        normalized = v.strip().lower()
        if normalized not in ALLOWED_UNITS:
            raise ValueError(f"Unsupported unit: '{v}'. Must be one of {sorted(ALLOWED_UNITS)}")
        return normalized


class Quantity(BaseModel):
    """Exact decimal commodity quantity with unit."""

    model_config = ConfigDict(frozen=True)

    value: Decimal = Field(..., description="Strictly positive finite quantity")
    unit: str = Field(default="quintal", description="Unit of measurement")

    @field_validator("value")
    @classmethod
    def validate_positive_finite(cls, v: Decimal) -> Decimal:
        if not v.is_finite():
            raise ValueError(f"Quantity must be finite, got: {v}")
        if v <= 0:
            raise ValueError(f"Quantity must be strictly positive, got: {v}")
        return v

    @field_validator("unit")
    @classmethod
    def validate_unit(cls, v: str) -> str:
        normalized = v.strip().lower()
        if normalized not in ALLOWED_UNITS:
            raise ValueError(f"Unsupported unit: '{v}'. Must be one of {sorted(ALLOWED_UNITS)}")
        return normalized
