"""
services/pod_service.py

PrintfulManager — Handles all Printful API interactions.
Responsibilities:
  - Format order data from DB to Printful API payload
  - Create/cancel orders on Printful
  - Fetch shipping rates
  - Sync product catalog

Also includes PrintifyManager for optional Printify support.

Docs: https://developers.printful.com/docs/

Design: Strategy pattern — both managers share a PODProviderBase interface.
Use PODServiceFactory.get_provider() to get the active provider.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Optional

import requests
from django.conf import settings

logger = logging.getLogger(__name__)

# Printful API base URL
PRINTFUL_API_BASE = "https://api.printful.com"
PRINTIFY_API_BASE = "https://api.printify.com/v1"

# Request timeout in seconds
REQUEST_TIMEOUT = 30


# ============================================================
# Data Transfer Objects
# ============================================================

@dataclass(frozen=True)
class PODOrderResult:
    """Returned after successfully submitting an order to a POD provider."""
    provider: str               # "printful" or "printify"
    external_order_id: str      # Provider's order ID
    status: str                 # Provider's status string
    estimated_cost: Optional[float]
    raw_response: dict[str, Any]


@dataclass(frozen=True)
class ShippingRate:
    """A single shipping rate option from POD provider."""
    id: str
    name: str                   # e.g. "STANDARD", "EXPRESS"
    rate: float                 # Cost in USD
    currency: str
    min_delivery_days: Optional[int]
    max_delivery_days: Optional[int]


# ============================================================
# Abstract Base — POD Provider Interface
# ============================================================

class PODProviderBase(ABC):
    """
    Abstract interface for POD fulfillment providers.
    Implement this to add Gooten, Gelato, or other providers.
    """

    @abstractmethod
    def create_order(self, order: Any) -> PODOrderResult:
        """Submit an order for fulfillment. 'order' is orders.models.Order."""
        ...

    @abstractmethod
    def cancel_order(self, external_order_id: str) -> bool:
        """Cancel a submitted order. Returns True if successful."""
        ...

    @abstractmethod
    def get_shipping_rates(
        self,
        address: dict[str, str],
        items: list[dict[str, Any]],
    ) -> list[ShippingRate]:
        """Fetch available shipping rates for given address and items."""
        ...

    @abstractmethod
    def get_order_status(self, external_order_id: str) -> dict[str, Any]:
        """Fetch current status of an order from the provider."""
        ...


# ============================================================
# Printful Manager
# ============================================================

class PrintfulManager(PODProviderBase):
    """
    Manages Printful API integration.
    API Reference: https://developers.printful.com/docs/

    Usage:
        manager = PrintfulManager()
        result = manager.create_order(order)
    """

    def __init__(self) -> None:
        self._api_key: str = settings.PRINTFUL_API_KEY
        self._store_id: str = settings.PRINTFUL_STORE_ID
        self._session: requests.Session = self._build_session()

    def _build_session(self) -> requests.Session:
        """Build a reusable requests session with auth headers."""
        session = requests.Session()
        session.headers.update({
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
            "X-PF-Store-Id": self._store_id,
        })
        return session

    def _request(
        self,
        method: str,
        endpoint: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """
        Internal HTTP request helper with error handling.
        Raises PrintfulAPIError on non-2xx responses.
        """
        url = f"{PRINTFUL_API_BASE}{endpoint}"
        try:
            response = self._session.request(
                method=method,
                url=url,
                timeout=REQUEST_TIMEOUT,
                **kwargs,
            )
            response.raise_for_status()
            return response.json()

        except requests.HTTPError as exc:
            error_body = {}
            try:
                error_body = exc.response.json()
            except Exception:
                pass
            logger.error(
                "Printful API HTTP error | %s %s | status=%s | body=%s",
                method, endpoint, exc.response.status_code, error_body,
            )
            raise PrintfulAPIError(
                f"Printful API error {exc.response.status_code}: "
                f"{error_body.get('error', {}).get('message', str(exc))}"
            ) from exc

        except requests.RequestException as exc:
            logger.error("Printful API request failed: %s", exc, exc_info=True)
            raise PrintfulAPIError(f"Network error contacting Printful: {exc}") from exc

    # ----------------------------------------------------------
    # Format Order Payload
    # ----------------------------------------------------------

    def _format_order_payload(self, order: Any) -> dict[str, Any]:
        """
        Convert a Django Order model instance into Printful API payload.

        Printful order structure:
        {
          "external_id": "POD-XXXXXXXX",
          "shipping": "STANDARD",
          "recipient": { ... },
          "items": [
            {
              "external_variant_id": "...",   ← our variant ID in Printful
              "quantity": 2,
              "retail_price": "29.99",
            }
          ]
        }
        """
        shipping_address = order.shipping_address
        recipient = shipping_address.to_printful_dict()

        items: list[dict[str, Any]] = []
        for item in order.items.select_related("variant").all():
            if not item.printful_variant_id:
                logger.warning(
                    "OrderItem %s has no printful_variant_id — skipping",
                    item.sku,
                )
                continue
            items.append({
                "external_variant_id": item.printful_variant_id,
                "quantity": item.quantity,
                "retail_price": str(item.unit_price),
                "name": item.product_name,
            })

        return {
            "external_id": order.order_number,
            "shipping": "STANDARD",
            "recipient": recipient,
            "items": items,
            "retail_costs": {
                "subtotal": str(order.subtotal),
                "shipping": str(order.shipping_cost),
                "total": str(order.total),
            },
            "packing_slip": {
                "email": order.email,
                "message": "Thank you for your order!",
                "logo_url": "",
            },
        }

    # ----------------------------------------------------------
    # Public API Methods
    # ----------------------------------------------------------

    def create_order(self, order: Any, confirm: bool = True) -> PODOrderResult:
        """
        Submit an order to Printful for fulfillment.

        Args:
            order: orders.models.Order instance
            confirm: If True, immediately confirm (charge Printful balance).
                     If False, create as draft for manual review.

        Returns:
            PODOrderResult with Printful's order ID
        """
        payload = self._format_order_payload(order)
        endpoint = "/orders"
        if confirm:
            endpoint = "/orders?confirm=true"

        response = self._request("POST", endpoint, json=payload)

        result_data = response.get("result", {})
        printful_order_id = str(result_data.get("id", ""))
        status = result_data.get("status", "unknown")

        logger.info(
            "Printful order created | pf_id=%s | status=%s | internal=%s",
            printful_order_id, status, order.order_number,
        )

        return PODOrderResult(
            provider="printful",
            external_order_id=printful_order_id,
            status=status,
            estimated_cost=result_data.get("costs", {}).get("total"),
            raw_response=response,
        )

    def cancel_order(self, external_order_id: str) -> bool:
        """
        Cancel a Printful order.
        Only possible if status is 'draft' or 'pending'.
        """
        try:
            self._request("DELETE", f"/orders/{external_order_id}")
            logger.info("Printful order cancelled | pf_id=%s", external_order_id)
            return True
        except PrintfulAPIError as exc:
            logger.error("Failed to cancel Printful order %s: %s", external_order_id, exc)
            return False

    def get_shipping_rates(
        self,
        address: dict[str, str],
        items: list[dict[str, Any]],
    ) -> list[ShippingRate]:
        """
        Fetch shipping rates for a given address and list of items.

        Args:
            address: Recipient dict with country_code, state_code, zip, city
            items: List of {"external_variant_id": "...", "quantity": 1}
        """
        payload = {
            "recipient": address,
            "items": items,
            "currency": "USD",
            "locale": "en_US",
        }
        response = self._request("POST", "/shipping/rates", json=payload)

        rates: list[ShippingRate] = []
        for rate_data in response.get("result", []):
            rates.append(ShippingRate(
                id=rate_data.get("id", ""),
                name=rate_data.get("name", ""),
                rate=float(rate_data.get("rate", 0)),
                currency=rate_data.get("currency", "USD"),
                min_delivery_days=rate_data.get("minDeliveryDays"),
                max_delivery_days=rate_data.get("maxDeliveryDays"),
            ))

        return rates

    def get_order_status(self, external_order_id: str) -> dict[str, Any]:
        """Fetch the current status and tracking info for a Printful order."""
        response = self._request("GET", f"/orders/{external_order_id}")
        return response.get("result", {})

    def confirm_draft_order(self, external_order_id: str) -> dict[str, Any]:
        """Confirm a draft Printful order (triggers production)."""
        response = self._request("POST", f"/orders/{external_order_id}/confirm")
        return response.get("result", {})


# ============================================================
# Printify Manager
# ============================================================

class PrintifyManager(PODProviderBase):
    """
    Manages Printify API integration.
    API Reference: https://developers.printify.com/

    Usage:
        manager = PrintifyManager()
        result = manager.create_order(order)
    """

    def __init__(self) -> None:
        self._api_key: str = settings.PRINTIFY_API_KEY
        self._shop_id: str = settings.PRINTIFY_SHOP_ID
        self._session: requests.Session = self._build_session()

    def _build_session(self) -> requests.Session:
        session = requests.Session()
        session.headers.update({
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        })
        return session

    def _request(
        self,
        method: str,
        endpoint: str,
        **kwargs: Any,
    ) -> dict[str, Any]:
        url = f"{PRINTIFY_API_BASE}{endpoint}"
        try:
            response = self._session.request(
                method=method,
                url=url,
                timeout=REQUEST_TIMEOUT,
                **kwargs,
            )
            response.raise_for_status()
            return response.json()

        except requests.HTTPError as exc:
            error_body = {}
            try:
                error_body = exc.response.json()
            except Exception:
                pass
            logger.error(
                "Printify API HTTP error | %s %s | status=%s | body=%s",
                method, endpoint, exc.response.status_code, error_body,
            )
            raise PrintifyAPIError(
                f"Printify API error {exc.response.status_code}: {error_body}"
            ) from exc

        except requests.RequestException as exc:
            logger.error("Printify API request failed: %s", exc, exc_info=True)
            raise PrintifyAPIError(f"Network error contacting Printify: {exc}") from exc

    def _format_order_payload(self, order: Any) -> dict[str, Any]:
        """Format Django Order to Printify API payload."""
        shipping_address = order.shipping_address

        line_items: list[dict[str, Any]] = []
        for item in order.items.select_related("variant").all():
            if not item.printify_variant_id:
                logger.warning(
                    "OrderItem %s has no printify_variant_id — skipping", item.sku
                )
                continue
            line_items.append({
                "product_id": item.variant.product.printify_product_id,
                "variant_id": int(item.printify_variant_id),
                "quantity": item.quantity,
            })

        return {
            "label": order.order_number,
            "line_items": line_items,
            "shipping_method": 1,  # Standard shipping (1 = standard, 2 = express)
            "is_printify_express": False,
            "send_shipping_notification": True,
            "address_to": {
                "first_name": shipping_address.full_name.split()[0],
                "last_name": " ".join(shipping_address.full_name.split()[1:]),
                "email": shipping_address.email,
                "phone": shipping_address.phone,
                "country": shipping_address.country,
                "region": shipping_address.state,
                "address1": shipping_address.address_line1,
                "address2": shipping_address.address_line2,
                "city": shipping_address.city,
                "zip": shipping_address.postal_code,
            },
        }

    def create_order(self, order: Any, send_to_production: bool = True) -> PODOrderResult:
        """Submit order to Printify."""
        payload = self._format_order_payload(order)
        endpoint = f"/shops/{self._shop_id}/orders.json"
        response = self._request("POST", endpoint, json=payload)

        printify_order_id = str(response.get("id", ""))
        status = response.get("status", "unknown")

        if send_to_production:
            self._send_to_production(printify_order_id)

        logger.info(
            "Printify order created | py_id=%s | status=%s | internal=%s",
            printify_order_id, status, order.order_number,
        )

        return PODOrderResult(
            provider="printify",
            external_order_id=printify_order_id,
            status=status,
            estimated_cost=None,
            raw_response=response,
        )

    def _send_to_production(self, printify_order_id: str) -> None:
        """Trigger production for a Printify order."""
        endpoint = f"/shops/{self._shop_id}/orders/{printify_order_id}/send_to_production.json"
        self._request("POST", endpoint)
        logger.info("Printify order sent to production | py_id=%s", printify_order_id)

    def cancel_order(self, external_order_id: str) -> bool:
        """Cancel a Printify order."""
        try:
            endpoint = f"/shops/{self._shop_id}/orders/{external_order_id}/cancel.json"
            self._request("POST", endpoint)
            logger.info("Printify order cancelled | py_id=%s", external_order_id)
            return True
        except PrintifyAPIError as exc:
            logger.error("Failed to cancel Printify order %s: %s", external_order_id, exc)
            return False

    def get_shipping_rates(
        self,
        address: dict[str, str],
        items: list[dict[str, Any]],
    ) -> list[ShippingRate]:
        """Printify does not expose a direct shipping rate endpoint — return empty list."""
        logger.warning("Printify does not support real-time shipping rate queries.")
        return []

    def get_order_status(self, external_order_id: str) -> dict[str, Any]:
        """Fetch Printify order status."""
        endpoint = f"/shops/{self._shop_id}/orders/{external_order_id}.json"
        return self._request("GET", endpoint)


# ============================================================
# Factory — Get active POD provider from settings
# ============================================================

class PODServiceFactory:
    """
    Factory that returns the configured POD provider.
    Reads POD_PROVIDER from settings (set via .env).

    Usage:
        provider = PODServiceFactory.get_provider()
        result = provider.create_order(order)
    """

    _PROVIDERS: dict[str, type[PODProviderBase]] = {
        "printful": PrintfulManager,
        "printify": PrintifyManager,
    }

    @classmethod
    def get_provider(cls, provider_name: str | None = None) -> PODProviderBase:
        """Return the active POD provider instance."""
        selected_provider: str = (
            (provider_name or "").strip().lower()
            if provider_name
            else getattr(settings, "POD_PROVIDER", "printful").lower()
        )
        try:
            from orders.models import FulfillmentSetting

            if not provider_name:
                active_provider = FulfillmentSetting.get_active_provider()
                if active_provider:
                    selected_provider = active_provider.lower()
        except Exception:
            # If DB isn't ready (e.g. migrations), fallback to env setting.
            pass
        provider_class = cls._PROVIDERS.get(selected_provider)

        if provider_class is None:
            raise ValueError(
                f"Unknown POD_PROVIDER '{selected_provider}'. "
                f"Valid options: {list(cls._PROVIDERS.keys())}"
            )

        return provider_class()

    @classmethod
    def register_provider(
        cls,
        name: str,
        provider_class: type[PODProviderBase],
    ) -> None:
        """Register a custom POD provider (for extensibility)."""
        cls._PROVIDERS[name] = provider_class


# ============================================================
# Custom Exceptions
# ============================================================

class PrintfulAPIError(Exception):
    """Raised when Printful API returns an error."""
    pass


class PrintifyAPIError(Exception):
    """Raised when Printify API returns an error."""
    pass
