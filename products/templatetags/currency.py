"""Template filters for currency formatting."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from django import template

register = template.Library()


@register.filter(name="usd")
def usd(value: object) -> str:
    """Format numeric value as USD with 2 decimals."""
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        return "$0.00"
    return f"${amount:,.2f}"
