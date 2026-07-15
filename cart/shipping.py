"""
Shipping quote logic for cart/checkout.

Rules are zone-based so local (near) and far destinations have different costs.
All amounts are USD.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, ROUND_HALF_UP

from .services import CartLine

_ZERO = Decimal("0.00")
_THOUSAND = Decimal("1000")

US_REMOTE_STATES = {"AK", "HI", "PR", "GU", "VI", "MP", "AS"}
NEAR_INTL_COUNTRIES = {
    "CA", "MX", "GB", "DE", "FR", "NL", "ES", "IT", "AU", "NZ", "JP", "KR", "SG", "VN"
}


@dataclass(frozen=True)
class ShippingQuote:
    """Resolved shipping quote in USD."""

    amount: Decimal
    zone_label: str
    country_code: str
    state_code: str


def _quantize_usd(amount: Decimal) -> Decimal:
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def quote_shipping(
    lines: list[CartLine],
    country_code: str,
    state_code: str = "",
) -> ShippingQuote:
    """
    Compute shipping by distance zone and cart size/weight.

    Zone rules:
    - US mainland: lower base fee
    - US remote states/territories: higher fee
    - Near international countries: medium fee
    - Far international countries: highest fee
    """

    normalized_country = (country_code or "US").strip().upper()[:2]
    normalized_state = (state_code or "").strip().upper()

    total_items = sum(max(line.quantity, 0) for line in lines)
    if total_items <= 0:
        return ShippingQuote(
            amount=_ZERO,
            zone_label="No shipping",
            country_code=normalized_country,
            state_code=normalized_state,
        )

    total_weight_grams = sum(
        max(line.variant.weight_grams, 0) * line.quantity for line in lines
    )
    total_weight_kg = Decimal(total_weight_grams) / _THOUSAND

    if normalized_country == "US" and normalized_state in US_REMOTE_STATES:
        base = Decimal("12.00")
        per_item = Decimal("1.75")
        per_kg = Decimal("4.00")
        zone = "US remote"
    elif normalized_country == "US":
        base = Decimal("5.99")
        per_item = Decimal("1.00")
        per_kg = Decimal("2.50")
        zone = "US mainland"
    elif normalized_country in NEAR_INTL_COUNTRIES:
        base = Decimal("9.99")
        per_item = Decimal("1.50")
        per_kg = Decimal("3.50")
        zone = "International near"
    else:
        base = Decimal("18.99")
        per_item = Decimal("2.50")
        per_kg = Decimal("5.50")
        zone = "International far"

    amount = base + (per_item * Decimal(max(total_items - 1, 0))) + (per_kg * total_weight_kg)
    return ShippingQuote(
        amount=_quantize_usd(amount),
        zone_label=zone,
        country_code=normalized_country,
        state_code=normalized_state,
    )
