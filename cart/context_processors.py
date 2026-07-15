"""
cart/context_processors.py

Injects cart item count into every template context.
Used for the cart icon badge in the navigation header.
"""

from django.http import HttpRequest


def cart_count(request: HttpRequest) -> dict:
    """Return the total number of items in the session cart."""
    cart: dict = request.session.get("cart", {})
    count: int = sum(item.get("quantity", 0) for item in cart.values())
    return {"cart_count": count}
