"""
services/stripe_service.py

StripeManager — Handles all Stripe API interactions.
Responsibilities:
  - Create PaymentIntent (for custom checkout flow)
  - Create Checkout Session (for Stripe-hosted checkout)
  - Verify and parse Webhook events
  - Handle refunds

Design: Stateless class with classmethods — no instantiation needed.
All credentials read from Django settings (environment variables).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Optional

import stripe
from django.conf import settings

logger = logging.getLogger(__name__)


# ============================================================
# Data Transfer Objects (DTOs)
# ============================================================

@dataclass(frozen=True)
class PaymentIntentResult:
    """Returned after creating a PaymentIntent."""
    client_secret: str
    payment_intent_id: str
    amount: int          # In cents
    currency: str
    status: str


@dataclass(frozen=True)
class CheckoutSessionResult:
    """Returned after creating a Checkout Session."""
    session_id: str
    checkout_url: str
    payment_intent_id: Optional[str]


@dataclass(frozen=True)
class WebhookEvent:
    """Parsed and verified Stripe webhook event."""
    event_type: str          # e.g. "payment_intent.succeeded"
    event_id: str
    payment_intent_id: Optional[str]
    session_id: Optional[str]
    amount_received: Optional[int]     # In cents
    customer_email: Optional[str]
    metadata: dict[str, Any]
    raw_event: dict[str, Any]


# ============================================================
# StripeManager
# ============================================================

class StripeManager:
    """
    Centralized Stripe API manager.
    All methods are classmethods — use StripeManager.create_payment_intent(...)
    """

    # Lazily configure stripe on first use
    _configured: bool = False

    @classmethod
    def _ensure_configured(cls) -> None:
        """Initialize Stripe SDK with secret key from settings."""
        if not cls._configured:
            stripe.api_key = settings.STRIPE_SECRET_KEY
            stripe.api_version = "2024-06-20"  # Pin API version for stability
            cls._configured = True

    # ----------------------------------------------------------
    # PaymentIntent — For custom checkout UI
    # ----------------------------------------------------------

    @classmethod
    def create_payment_intent(
        cls,
        amount_decimal: Decimal,
        currency: str = "usd",
        order_id: Optional[str] = None,
        customer_email: Optional[str] = None,
        metadata: Optional[dict[str, str]] = None,
    ) -> PaymentIntentResult:
        """
        Create a Stripe PaymentIntent.
        The client_secret is sent to the frontend to render Stripe Elements.

        Args:
            amount_decimal: Order total as Decimal (e.g. Decimal("29.99"))
            currency: ISO currency code (default: "usd")
            order_id: Internal order number for metadata tracking
            customer_email: Pre-fill email in Stripe
            metadata: Extra key-value pairs stored in Stripe

        Returns:
            PaymentIntentResult with client_secret for frontend
        """
        cls._ensure_configured()

        # Stripe requires integer cents: $29.99 → 2999
        amount_cents: int = int(amount_decimal * 100)

        intent_metadata: dict[str, str] = {
            **(metadata or {}),
        }
        if order_id:
            intent_metadata["order_id"] = order_id

        try:
            intent = stripe.PaymentIntent.create(
                amount=amount_cents,
                currency=currency,
                metadata=intent_metadata,
                receipt_email=customer_email,
                # Enable Apple Pay, Google Pay, Card automatically
                payment_method_types=["card"],
                automatic_payment_methods={"enabled": True, "allow_redirects": "never"},
            )

            logger.info(
                "PaymentIntent created | id=%s | amount=%s %s | order=%s",
                intent.id, amount_decimal, currency.upper(), order_id,
            )

            return PaymentIntentResult(
                client_secret=intent.client_secret,
                payment_intent_id=intent.id,
                amount=amount_cents,
                currency=currency,
                status=intent.status,
            )

        except stripe.StripeError as exc:
            logger.error("Stripe PaymentIntent creation failed: %s", exc, exc_info=True)
            raise StripeServiceError(f"Failed to create PaymentIntent: {exc}") from exc

    # ----------------------------------------------------------
    # Checkout Session — Stripe-hosted payment page
    # ----------------------------------------------------------

    @classmethod
    def create_checkout_session(
        cls,
        line_items: list[dict[str, Any]],
        order_number: str,
        customer_email: str,
        success_url: str,
        cancel_url: str,
        metadata: Optional[dict[str, str]] = None,
    ) -> CheckoutSessionResult:
        """
        Create a Stripe Checkout Session (hosted page).
        Supports Card, Apple Pay, Google Pay out of the box.

        Args:
            line_items: List of Stripe line_item dicts:
                [{"price_data": {"currency": "usd", "unit_amount": 2999,
                   "product_data": {"name": "Classic Tee"}}, "quantity": 1}]
            order_number: Internal order number stored in metadata
            customer_email: Pre-fills email field
            success_url: Redirect URL after successful payment (include ?session_id={CHECKOUT_SESSION_ID})
            cancel_url: Redirect URL if user cancels
            metadata: Extra metadata stored in Stripe session

        Returns:
            CheckoutSessionResult with redirect URL
        """
        cls._ensure_configured()

        session_metadata: dict[str, str] = {
            "order_number": order_number,
            **(metadata or {}),
        }

        try:
            session = stripe.checkout.Session.create(
                payment_method_types=["card"],
                line_items=line_items,
                mode="payment",
                customer_email=customer_email,
                success_url=success_url,
                cancel_url=cancel_url,
                metadata=session_metadata,
                # Enable Apple Pay / Google Pay via Payment Request Button
                payment_method_options={
                    "card": {
                        "request_three_d_secure": "automatic",
                    }
                },
                # Billing address collection
                billing_address_collection="auto",
                shipping_address_collection={
                    "allowed_countries": [
                        "US", "CA", "GB", "AU", "DE", "FR", "IT", "ES",
                        "NL", "JP", "KR", "SG", "VN",
                    ]
                },
                # Automatic tax calculation (requires Stripe Tax setup)
                # automatic_tax={"enabled": True},
            )

            logger.info(
                "Checkout Session created | id=%s | order=%s",
                session.id, order_number,
            )

            return CheckoutSessionResult(
                session_id=session.id,
                checkout_url=session.url,
                payment_intent_id=session.payment_intent,
            )

        except stripe.StripeError as exc:
            logger.error("Stripe Checkout Session creation failed: %s", exc, exc_info=True)
            raise StripeServiceError(f"Failed to create Checkout Session: {exc}") from exc

    # ----------------------------------------------------------
    # Webhook Verification & Parsing
    # ----------------------------------------------------------

    @classmethod
    def verify_webhook(
        cls,
        payload: bytes,
        sig_header: str,
    ) -> WebhookEvent:
        """
        Verify Stripe webhook signature and parse the event.
        MUST use raw bytes payload — do NOT parse with json.loads first.

        Args:
            payload: Raw request body bytes (request.body in Django)
            sig_header: Value of 'Stripe-Signature' HTTP header

        Returns:
            WebhookEvent DTO

        Raises:
            StripeWebhookError: If signature verification fails
        """
        cls._ensure_configured()

        try:
            event = stripe.Webhook.construct_event(
                payload=payload,
                sig_header=sig_header,
                secret=settings.STRIPE_WEBHOOK_SECRET,
            )
        except stripe.SignatureVerificationError as exc:
            logger.warning("Stripe webhook signature verification failed: %s", exc)
            raise StripeWebhookError("Invalid webhook signature") from exc
        except ValueError as exc:
            logger.warning("Stripe webhook payload invalid: %s", exc)
            raise StripeWebhookError("Invalid webhook payload") from exc

        # Parse event data
        event_object = event.get("data", {}).get("object", {})
        event_type: str = event["type"]

        # Extract common fields from different event types
        payment_intent_id: Optional[str] = None
        session_id: Optional[str] = None
        amount_received: Optional[int] = None
        customer_email: Optional[str] = None
        event_metadata: dict = {}

        if event_type.startswith("payment_intent."):
            payment_intent_id = event_object.get("id")
            amount_received = event_object.get("amount_received")
            customer_email = event_object.get("receipt_email")
            event_metadata = event_object.get("metadata", {})

        elif event_type.startswith("checkout.session."):
            session_id = event_object.get("id")
            payment_intent_id = event_object.get("payment_intent")
            customer_email = event_object.get("customer_email")
            amount_received = event_object.get("amount_total")
            event_metadata = event_object.get("metadata", {})

        logger.info(
            "Stripe webhook received | type=%s | pi=%s | session=%s",
            event_type, payment_intent_id, session_id,
        )

        return WebhookEvent(
            event_type=event_type,
            event_id=event["id"],
            payment_intent_id=payment_intent_id,
            session_id=session_id,
            amount_received=amount_received,
            customer_email=customer_email,
            metadata=event_metadata,
            raw_event=dict(event),
        )

    # ----------------------------------------------------------
    # Refund
    # ----------------------------------------------------------

    @classmethod
    def create_refund(
        cls,
        payment_intent_id: str,
        amount_decimal: Optional[Decimal] = None,
        reason: str = "requested_by_customer",
    ) -> dict[str, Any]:
        """
        Issue a full or partial refund on a PaymentIntent.

        Args:
            payment_intent_id: The Stripe PaymentIntent ID
            amount_decimal: Partial refund amount (None = full refund)
            reason: Stripe refund reason code

        Returns:
            Stripe Refund object as dict
        """
        cls._ensure_configured()

        refund_kwargs: dict[str, Any] = {
            "payment_intent": payment_intent_id,
            "reason": reason,
        }
        if amount_decimal is not None:
            refund_kwargs["amount"] = int(amount_decimal * 100)

        try:
            refund = stripe.Refund.create(**refund_kwargs)
            logger.info(
                "Stripe refund created | id=%s | pi=%s | amount=%s",
                refund.id, payment_intent_id, amount_decimal or "full",
            )
            return dict(refund)

        except stripe.StripeError as exc:
            logger.error("Stripe refund failed: %s", exc, exc_info=True)
            raise StripeServiceError(f"Refund failed: {exc}") from exc

    # ----------------------------------------------------------
    # Utility: Build line_items from Order for Checkout Session
    # ----------------------------------------------------------

    @classmethod
    def build_line_items_from_order(cls, order: Any) -> list[dict[str, Any]]:
        """
        Convert Order.items to Stripe Checkout line_items format.
        'order' is an orders.models.Order instance.
        """
        line_items: list[dict[str, Any]] = []

        for item in order.items.select_related("variant__product").all():
            line_items.append({
                "price_data": {
                    "currency": settings.STRIPE_CURRENCY,
                    "unit_amount": int(item.unit_price * 100),
                    "product_data": {
                        "name": item.product_name,
                        "description": item.variant_description or None,
                        # "images": [item.variant.variant_image.url] if ... else []
                    },
                },
                "quantity": item.quantity,
            })

        # Add shipping as a line item if present
        if order.shipping_cost > 0:
            line_items.append({
                "price_data": {
                    "currency": settings.STRIPE_CURRENCY,
                    "unit_amount": int(order.shipping_cost * 100),
                    "product_data": {"name": "Shipping"},
                },
                "quantity": 1,
            })

        return line_items


# ============================================================
# Custom Exceptions
# ============================================================

class StripeServiceError(Exception):
    """Raised when a Stripe API call fails unexpectedly."""
    pass


class StripeWebhookError(Exception):
    """Raised when webhook signature verification fails."""
    pass
