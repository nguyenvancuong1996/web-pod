"""
Cart service layer.

Keeps session-cart and price calculation logic out of views.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.http import HttpRequest

from products.models import ProductVariant


@dataclass(frozen=True)
class CartLine:
    """Resolved cart row with validated variant data."""

    variant: ProductVariant
    quantity: int
    unit_price: Decimal
    line_total: Decimal
    image_url: str


def get_session_cart(request: HttpRequest) -> dict[str, dict[str, Any]]:
    """Return the mutable cart map stored in session."""

    return request.session.setdefault("cart", {})


def cart_count(cart: dict[str, dict[str, Any]]) -> int:
    """Compute total quantity in cart."""

    return sum(int(item.get("quantity", 0)) for item in cart.values())


def save_session_cart(request: HttpRequest, cart: dict[str, dict[str, Any]]) -> None:
    """Persist cart in session and mark modified."""

    request.session["cart"] = cart
    request.session.modified = True


def resolve_cart_lines(request: HttpRequest) -> list[CartLine]:
    """
    Resolve session cart entries into validated variant-backed lines.
    Invalid or inactive variants are ignored.
    """

    cart = get_session_cart(request)
    if not cart:
        return []

    variant_ids = [int(raw_id) for raw_id in cart.keys() if str(raw_id).isdigit()]
    variants = (
        ProductVariant.objects.filter(pk__in=variant_ids, is_active=True)
        .select_related("product")
        .prefetch_related("attribute_values__attribute")
    )
    variant_map = {variant.pk: variant for variant in variants}

    lines: list[CartLine] = []
    for raw_variant_id, row in cart.items():
        if not str(raw_variant_id).isdigit():
            continue
        variant = variant_map.get(int(raw_variant_id))
        if not variant:
            continue
        quantity = max(int(row.get("quantity", 1)), 1)
        unit_price = variant.price
        image_url = variant.variant_image.url if variant.variant_image else ""
        lines.append(
            CartLine(
                variant=variant,
                quantity=quantity,
                unit_price=unit_price,
                line_total=unit_price * quantity,
                image_url=image_url,
            )
        )
    return lines


def compute_cart_subtotal(lines: list[CartLine]) -> Decimal:
    """Compute subtotal across resolved lines."""

    return sum((line.line_total for line in lines), Decimal("0.00"))
