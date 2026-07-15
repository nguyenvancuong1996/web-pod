"""
orders/models.py

Order and OrderItem models with full lifecycle state machine.
Integrates with Stripe (payment) and Printful/Printify (fulfillment).
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Optional

from django.contrib.auth import get_user_model
from django.core.validators import MinValueValidator
from django.db import models, transaction
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from products.models import ProductVariant

User = get_user_model()


class InventoryReservationError(Exception):
    """Raised when inventory cannot be deducted for a paid order."""


# ============================================================
# Stripe Webhook Idempotency Table
# ============================================================

class StripeWebhookEvent(models.Model):
    """
    Idempotency store for Stripe webhook events.
    Prevents duplicate processing when Stripe retries delivery.

    Stripe guarantees at-least-once delivery — the same event_id
    can arrive multiple times. We use get_or_create(event_id) as
    the idempotency gate before dispatching any Celery task.

    Usage:
        _, created = StripeWebhookEvent.objects.get_or_create(
            event_id=event.event_id,
            defaults={"event_type": event.event_type}
        )
        if not created:
            return already_processed_response
    """

    event_id: str = models.CharField(
        _("Stripe Event ID"),
        max_length=255,
        unique=True,                # DB-level uniqueness constraint
        db_index=True,
        help_text=_("Stripe evt_... identifier — unique per event"),
    )
    event_type: str = models.CharField(_("Event Type"), max_length=100)
    order: Optional[object] = models.ForeignKey(
        "Order",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="webhook_events",
        verbose_name=_("Order"),
    )
    received_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)
    processed: bool = models.BooleanField(
        _("Processed"),
        default=False,
        help_text=_("Set True after the Celery task completes successfully"),
    )
    error_message: str = models.TextField(_("Error"), blank=True)

    class Meta:
        verbose_name = _("Stripe Webhook Event")
        verbose_name_plural = _("Stripe Webhook Events")
        ordering = ["-received_at"]
        indexes = [
            models.Index(fields=["event_id"]),
            models.Index(fields=["event_type", "received_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.event_type} | {self.event_id}"

    def mark_processed(self, order: Optional[object] = None) -> None:
        """Mark this webhook event as fully processed."""
        update_fields = ["processed", "error_message"]
        self.processed = True
        self.error_message = ""
        if order is not None:
            self.order = order  # type: ignore[assignment]
            update_fields.append("order")
        self.save(update_fields=update_fields)


class FulfillmentSetting(models.Model):
    """Admin-configurable fulfillment provider settings."""

    class Provider(models.TextChoices):
        PRINTFUL = "printful", _("Printful")
        PRINTIFY = "printify", _("Printify")

    name: str = models.CharField(_("Name"), max_length=120, default="Default Fulfillment")
    provider: str = models.CharField(
        _("Provider"),
        max_length=20,
        choices=Provider.choices,
        default=Provider.PRINTFUL,
        db_index=True,
    )
    is_active: bool = models.BooleanField(_("Active"), default=True)
    auto_submit_on_paid: bool = models.BooleanField(
        _("Auto Submit On Paid"),
        default=True,
        help_text=_("When disabled, paid orders wait for manual fulfillment action."),
    )
    notes: str = models.TextField(_("Notes"), blank=True)
    created_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)
    updated_at: models.DateTimeField = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Fulfillment Setting")
        verbose_name_plural = _("Fulfillment Settings")
        ordering = ["-updated_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["is_active"],
                condition=models.Q(is_active=True),
                name="unique_active_fulfillment_setting",
            )
        ]

    def __str__(self) -> str:
        marker = " (active)" if self.is_active else ""
        return f"{self.name}: {self.provider}{marker}"

    @classmethod
    def get_active_provider(cls) -> str | None:
        setting = cls.objects.filter(is_active=True).order_by("-updated_at").first()
        return setting.provider if setting else None


class FulfillmentSubmission(models.Model):
    """Persist fulfillment payloads before/after sending to external workshop."""

    class Status(models.TextChoices):
        DRAFT = "draft", _("Draft")
        QUEUED = "queued", _("Queued")
        SENT = "sent", _("Sent")
        FAILED = "failed", _("Failed")

    order: object = models.ForeignKey(
        "Order",
        on_delete=models.CASCADE,
        related_name="fulfillment_submissions",
        verbose_name=_("Order"),
    )
    provider: str = models.CharField(_("Provider"), max_length=50, default="flashship")
    status: str = models.CharField(
        _("Status"),
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        db_index=True,
    )
    payload: dict = models.JSONField(_("Payload"), default=dict, blank=True)
    response_payload: dict = models.JSONField(_("Response Payload"), default=dict, blank=True)
    external_submission_id: str = models.CharField(
        _("External Submission ID"),
        max_length=255,
        blank=True,
        db_index=True,
    )
    error_message: str = models.TextField(_("Error Message"), blank=True)
    queued_at: Optional[models.DateTimeField] = models.DateTimeField(
        _("Queued At"),
        null=True,
        blank=True,
    )
    sent_at: Optional[models.DateTimeField] = models.DateTimeField(
        _("Sent At"),
        null=True,
        blank=True,
    )
    created_by: Optional[User] = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_fulfillment_submissions",
        verbose_name=_("Created By"),
    )
    created_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)
    updated_at: models.DateTimeField = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Fulfillment Submission")
        verbose_name_plural = _("Fulfillment Submissions")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["provider", "status", "created_at"]),
            models.Index(fields=["order", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.order.order_number}:{self.provider}:{self.status}"

    def mark_queued(self) -> None:
        self.status = self.Status.QUEUED
        self.queued_at = timezone.now()
        self.error_message = ""
        self.save(update_fields=["status", "queued_at", "error_message", "updated_at"])

    def mark_sent(self, external_submission_id: str, response_payload: dict | None = None) -> None:
        self.status = self.Status.SENT
        self.external_submission_id = external_submission_id
        self.response_payload = response_payload or {}
        self.sent_at = timezone.now()
        self.error_message = ""
        self.save(
            update_fields=[
                "status",
                "external_submission_id",
                "response_payload",
                "sent_at",
                "error_message",
                "updated_at",
            ]
        )

    def mark_failed(self, message: str, response_payload: dict | None = None) -> None:
        self.status = self.Status.FAILED
        self.error_message = message
        if response_payload is not None:
            self.response_payload = response_payload
        self.save(update_fields=["status", "error_message", "response_payload", "updated_at"])


# ============================================================
# Order
# ============================================================

class Order(models.Model):
    """
    A customer order. Tracks the full lifecycle from cart submission
    to POD fulfillment and shipping.

    State Machine:
      PENDING → PAYMENT_FAILED (payment failed, retry allowed)
      PENDING → PAID (Stripe webhook: payment_intent.succeeded)
      PAID    → FULFILLING (Celery task: POD API called)
      FULFILLING → SHIPPED (POD webhook: shipment created)
      SHIPPED → DELIVERED
      ANY     → CANCELLED / REFUNDED
    """

    class Status(models.TextChoices):
        PENDING = "pending", _("Pending Payment")
        PAYMENT_FAILED = "payment_failed", _("Payment Failed")
        PAID = "paid", _("Paid")
        FULFILLING = "fulfilling", _("Fulfilling")
        SHIPPED = "shipped", _("Shipped")
        DELIVERED = "delivered", _("Delivered")
        CANCELLED = "cancelled", _("Cancelled")
        REFUNDED = "refunded", _("Refunded")

    class PaymentMethod(models.TextChoices):
        STRIPE = "stripe", _("Stripe (Global)")
        COD = "cod", _("Cash on Delivery")

    # Unique public-facing order reference (not sequential for security)
    order_number: str = models.CharField(
        _("Order Number"),
        max_length=32,
        unique=True,
        editable=False,
    )

    # Customer — null=True allows guest checkout
    user: Optional[User] = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="orders",
        verbose_name=_("Customer"),
    )
    email: str = models.EmailField(_("Email"), db_index=True)

    # Status
    status: str = models.CharField(
        _("Status"),
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
        db_index=True,
    )
    payment_method: str = models.CharField(
        _("Payment Method"),
        max_length=20,
        choices=PaymentMethod.choices,
        default=PaymentMethod.STRIPE,
        db_index=True,
    )

    # Pricing
    subtotal: Decimal = models.DecimalField(
        _("Subtotal"), max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    shipping_cost: Decimal = models.DecimalField(
        _("Shipping Cost"), max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    discount_amount: Decimal = models.DecimalField(
        _("Discount"), max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    tax_amount: Decimal = models.DecimalField(
        _("Tax"), max_digits=10, decimal_places=2, default=Decimal("0.00")
    )
    total: Decimal = models.DecimalField(
        _("Total"), max_digits=10, decimal_places=2, default=Decimal("0.00")
    )

    # Stripe
    stripe_payment_intent_id: str = models.CharField(
        _("Stripe Payment Intent ID"), max_length=255, blank=True, db_index=True
    )
    stripe_checkout_session_id: str = models.CharField(
        _("Stripe Checkout Session ID"), max_length=255, blank=True
    )

    # POD Fulfillment
    printful_order_id: str = models.CharField(
        _("Printful Order ID"), max_length=255, blank=True, db_index=True
    )
    printify_order_id: str = models.CharField(
        _("Printify Order ID"), max_length=255, blank=True, db_index=True
    )
    fulfillment_provider: str = models.CharField(
        _("Fulfillment Provider"), max_length=50, blank=True
    )

    # Shipping
    tracking_number: str = models.CharField(
        _("Tracking Number"), max_length=255, blank=True
    )
    tracking_url: str = models.URLField(_("Tracking URL"), blank=True)
    carrier: str = models.CharField(_("Carrier"), max_length=100, blank=True)
    shipped_at: Optional[models.DateTimeField] = models.DateTimeField(
        _("Shipped At"), null=True, blank=True
    )
    delivered_at: Optional[models.DateTimeField] = models.DateTimeField(
        _("Delivered At"), null=True, blank=True
    )

    # Internal notes
    notes: str = models.TextField(_("Internal Notes"), blank=True)
    inventory_deducted_at: Optional[models.DateTimeField] = models.DateTimeField(
        _("Inventory Deducted At"),
        null=True,
        blank=True,
        help_text=_("Timestamp when variant stock was decremented after payment."),
    )
    payment_confirmed_email_sent_at: Optional[models.DateTimeField] = models.DateTimeField(
        _("Payment Confirmed Email Sent At"),
        null=True,
        blank=True,
        help_text=_("Timestamp when customer payment-success email was sent."),
    )

    created_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)
    updated_at: models.DateTimeField = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Order")
        verbose_name_plural = _("Orders")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["order_number"]),
            models.Index(fields=["status", "created_at"]),
            models.Index(fields=["email"]),
            models.Index(fields=["stripe_payment_intent_id"]),
        ]

    def __str__(self) -> str:
        return f"Order #{self.order_number} ({self.get_status_display()})"

    def save(self, *args, **kwargs) -> None:
        is_new = self._state.adding
        previous_status = None
        if not is_new and self.pk:
            previous_status = (
                Order.objects.filter(pk=self.pk).values_list("status", flat=True).first()
            )
        if not self.order_number:
            self.order_number = self._generate_order_number()
        self.total = self._calculate_total()
        super().save(*args, **kwargs)
        if is_new:
            self._record_status_event(
                status=self.status,
                note="Order created.",
            )
        elif previous_status and previous_status != self.status:
            self._record_status_event(
                status=self.status,
                note=f"Status changed from {previous_status}.",
            )

    # ------ Business Logic ------

    @staticmethod
    def _generate_order_number() -> str:
        """Generate a short unique order number: POD-A1B2C3D4"""
        return f"POD-{uuid.uuid4().hex[:8].upper()}"

    def _calculate_total(self) -> Decimal:
        """Compute total from components."""
        return (
            self.subtotal
            + self.shipping_cost
            + self.tax_amount
            - self.discount_amount
        )

    def recalculate_subtotal(self) -> None:
        """Recompute subtotal from order items and save."""
        self.subtotal = sum(
            item.line_total for item in self.items.all()
        ) or Decimal("0.00")
        self.save()

    def mark_as_paid(self, payment_intent_id: str) -> bool:
        """
        Atomically transition PENDING → PAID.

        Uses a conditional UPDATE (WHERE status='pending') instead of
        read-then-write, preventing race conditions when multiple Celery
        workers process duplicate Stripe webhooks simultaneously.

        Returns:
            True  — transition succeeded (this caller "won" the race)
            False — order was already in a non-PENDING state (idempotent no-op)
        """
        rows_updated: int = Order.objects.filter(
            pk=self.pk,
            status=self.Status.PENDING,          # Guard: only from PENDING
        ).update(
            status=self.Status.PAID,
            stripe_payment_intent_id=payment_intent_id,
        )
        if rows_updated:
            self.refresh_from_db(fields=["status", "stripe_payment_intent_id"])
            self._record_status_event(
                status=self.Status.PAID,
                note=f"Payment confirmed: {payment_intent_id}",
            )
            return True
        # Already transitioned by another worker — not an error
        return False

    def deduct_inventory_once(self) -> bool:
        """
        Deduct stock for all order items exactly once.

        Returns:
            True if stock was deducted in this call.
            False if stock was already deducted earlier.

        Raises:
            InventoryReservationError: when one or more variants are unavailable
            or do not have enough stock.
        """
        with transaction.atomic():
            locked_order = (
                Order.objects.select_for_update()
                .prefetch_related("items")
                .get(pk=self.pk)
            )
            if locked_order.inventory_deducted_at:
                self.inventory_deducted_at = locked_order.inventory_deducted_at
                return False

            allowed_statuses = {
                self.Status.PAID,
                self.Status.FULFILLING,
                self.Status.SHIPPED,
                self.Status.DELIVERED,
            }
            if locked_order.status not in allowed_statuses:
                raise InventoryReservationError(
                    f"Order {locked_order.order_number} ở trạng thái "
                    f"'{locked_order.status}' không hợp lệ để trừ kho."
                )

            qty_by_variant: dict[int, int] = {}
            for item in locked_order.items.all():
                if not item.variant_id:
                    continue
                qty_by_variant[item.variant_id] = (
                    qty_by_variant.get(item.variant_id, 0) + item.quantity
                )

            if qty_by_variant:
                variants = {
                    variant.pk: variant
                    for variant in ProductVariant.objects.select_for_update().filter(
                        pk__in=qty_by_variant.keys(),
                        is_active=True,
                    )
                }

                for variant_id, required_qty in qty_by_variant.items():
                    variant = variants.get(variant_id)
                    if variant is None:
                        raise InventoryReservationError(
                            f"Variant {variant_id} không tồn tại hoặc đã bị vô hiệu hóa."
                        )
                    if variant.stock != -1 and variant.stock < required_qty:
                        raise InventoryReservationError(
                            f"Không đủ tồn kho cho SKU {variant.sku}. "
                            f"Cần {required_qty}, còn {variant.stock}."
                        )

                for variant_id, required_qty in qty_by_variant.items():
                    variant = variants[variant_id]
                    if variant.stock == -1:
                        continue
                    updated = ProductVariant.objects.filter(
                        pk=variant.pk,
                        stock__gte=required_qty,
                    ).update(stock=models.F("stock") - required_qty)
                    if not updated:
                        raise InventoryReservationError(
                            f"Race condition khi trừ kho SKU {variant.sku}. "
                            "Vui lòng thử lại."
                        )

            locked_order.inventory_deducted_at = timezone.now()
            locked_order.save(update_fields=["inventory_deducted_at"])
            self.inventory_deducted_at = locked_order.inventory_deducted_at
            return True

    def mark_as_fulfilling(self, provider: str, provider_order_id: str) -> bool:
        """
        Atomically transition PAID → FULFILLING.

        The conditional WHERE status='paid' ensures only one Celery task
        can successfully transition the order. Concurrent duplicate tasks
        will find 0 rows updated and abort gracefully.

        Returns:
            True  — transition succeeded
            False — order already fulfilling/shipped (concurrent duplicate)
        """
        update_kwargs: dict = {
            "status": self.Status.FULFILLING,
            "fulfillment_provider": provider,
        }
        update_kwargs.update(self._provider_order_id_update_kwargs(provider, provider_order_id))

        rows_updated: int = Order.objects.filter(
            pk=self.pk,
            status=self.Status.PAID,             # Guard: only from PAID
        ).update(**update_kwargs)

        if rows_updated:
            self.refresh_from_db()
            self._record_status_event(
                status=self.Status.FULFILLING,
                note=f"Submitted to {provider}: {provider_order_id}",
            )
            return True
        return False

    @staticmethod
    def _provider_order_id_field(provider: str) -> str:
        provider_key = (provider or "").strip().lower()
        field_map = {
            "printful": "printful_order_id",
            "printify": "printify_order_id",
        }
        return field_map.get(provider_key, "")

    @classmethod
    def _provider_order_id_update_kwargs(
        cls,
        provider: str,
        provider_order_id: str,
    ) -> dict[str, str]:
        field_name = cls._provider_order_id_field(provider)
        if not field_name:
            return {}
        return {field_name: provider_order_id}

    def get_provider_order_id(self, provider: str | None = None) -> str:
        """
        Return external provider order id for a specific provider.

        If provider is None, tries fulfillment_provider first then safe fallback.
        """
        provider_name = (provider or self.fulfillment_provider or "").strip().lower()
        field_name = self._provider_order_id_field(provider_name)
        if field_name:
            return str(getattr(self, field_name, "") or "")
        # Backward-compatible fallback when provider is missing.
        return str(self.printful_order_id or self.printify_order_id or "")

    def mark_as_shipped(
        self,
        tracking_number: str,
        tracking_url: str = "",
        carrier: str = "",
    ) -> bool:
        """Atomically transition FULFILLING → SHIPPED."""
        from django.utils import timezone
        rows_updated: int = Order.objects.filter(
            pk=self.pk,
            status=self.Status.FULFILLING,       # Guard: only from FULFILLING
        ).update(
            status=self.Status.SHIPPED,
            tracking_number=tracking_number,
            tracking_url=tracking_url,
            carrier=carrier,
            shipped_at=timezone.now(),
        )
        if rows_updated:
            self.refresh_from_db()
            self._record_status_event(
                status=self.Status.SHIPPED,
                note=f"Tracking: {tracking_number}",
            )
            return True
        return False

    def mark_payment_confirmation_email_sent(self) -> bool:
        """Mark payment-success email as sent exactly once."""
        rows_updated = Order.objects.filter(
            pk=self.pk,
            payment_confirmed_email_sent_at__isnull=True,
        ).update(payment_confirmed_email_sent_at=timezone.now())
        if rows_updated:
            self.refresh_from_db(fields=["payment_confirmed_email_sent_at"])
            return True
        return False

    def _record_status_event(self, status: str, note: str = "") -> None:
        OrderStatusEvent.objects.create(
            order=self,
            status=status,
            note=note,
        )

    @property
    def is_cancellable(self) -> bool:
        """Orders can only be cancelled before fulfillment starts."""
        return self.status in {self.Status.PENDING, self.Status.PAYMENT_FAILED}

    @property
    def status_badge_color(self) -> str:
        """CSS color class for admin badge display."""
        color_map = {
            self.Status.PENDING: "yellow",
            self.Status.PAYMENT_FAILED: "red",
            self.Status.PAID: "blue",
            self.Status.FULFILLING: "purple",
            self.Status.SHIPPED: "indigo",
            self.Status.DELIVERED: "green",
            self.Status.CANCELLED: "gray",
            self.Status.REFUNDED: "orange",
        }
        return color_map.get(self.status, "gray")


# ============================================================
# Shipping Address (embedded in OrderItem for simplicity)
# ============================================================

class ShippingAddress(models.Model):
    """
    Normalized shipping address linked to an Order.
    Stored separately to support address book in future.
    """

    order: Order = models.OneToOneField(
        Order,
        on_delete=models.CASCADE,
        related_name="shipping_address",
        verbose_name=_("Order"),
    )
    full_name: str = models.CharField(_("Full Name"), max_length=255)
    email: str = models.EmailField(_("Email"))
    phone: str = models.CharField(_("Phone"), max_length=30, blank=True)
    address_line1: str = models.CharField(_("Address Line 1"), max_length=255)
    address_line2: str = models.CharField(_("Address Line 2"), max_length=255, blank=True)
    city: str = models.CharField(_("City"), max_length=100)
    state: str = models.CharField(_("State / Province"), max_length=100)
    postal_code: str = models.CharField(_("Postal Code"), max_length=20)
    country: str = models.CharField(
        _("Country Code"),
        max_length=2,
        help_text=_("ISO 3166-1 alpha-2, e.g. US, GB, DE"),
    )

    class Meta:
        verbose_name = _("Shipping Address")
        verbose_name_plural = _("Shipping Addresses")

    def __str__(self) -> str:
        return f"{self.full_name}, {self.city}, {self.country}"

    def to_printful_dict(self) -> dict:
        """Format address for Printful API payload."""
        return {
            "name": self.full_name,
            "email": self.email,
            "phone": self.phone,
            "address1": self.address_line1,
            "address2": self.address_line2,
            "city": self.city,
            "state_code": self.state,
            "zip": self.postal_code,
            "country_code": self.country,
        }


class OrderStatusEvent(models.Model):
    """Immutable order status timeline event."""

    order: Order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="status_events",
        verbose_name=_("Order"),
    )
    status: str = models.CharField(
        _("Status"),
        max_length=20,
        choices=Order.Status.choices,
        db_index=True,
    )
    note: str = models.CharField(_("Note"), max_length=500, blank=True)
    created_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Order Status Event")
        verbose_name_plural = _("Order Status Events")
        ordering = ["created_at", "id"]
        indexes = [
            models.Index(fields=["order", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.order.order_number}:{self.status}"


# ============================================================
# Order Item
# ============================================================

class OrderItem(models.Model):
    """
    A single line item in an order. Captures snapshot of product/price
    at the time of purchase (price may change later).
    """

    order: Order = models.ForeignKey(
        Order,
        on_delete=models.CASCADE,
        related_name="items",
        verbose_name=_("Order"),
    )
    variant: Optional[ProductVariant] = models.ForeignKey(
        ProductVariant,
        on_delete=models.SET_NULL,
        null=True,
        related_name="order_items",
        verbose_name=_("Variant"),
    )

    # Snapshot of product data at time of purchase
    product_name: str = models.CharField(_("Product Name"), max_length=500)
    variant_description: str = models.CharField(
        _("Variant Description"),
        max_length=500,
        blank=True,
        help_text=_("e.g. 'Size: L / Color: Navy'"),
    )
    sku: str = models.CharField(_("SKU"), max_length=255)
    unit_price: Decimal = models.DecimalField(
        _("Unit Price"),
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    quantity: int = models.PositiveIntegerField(
        _("Quantity"),
        default=1,
        validators=[MinValueValidator(1)],
    )

    # POD variant IDs for fulfillment
    printful_variant_id: str = models.CharField(
        _("Printful Variant ID"), max_length=255, blank=True
    )
    printify_variant_id: str = models.CharField(
        _("Printify Variant ID"), max_length=255, blank=True
    )

    class Meta:
        verbose_name = _("Order Item")
        verbose_name_plural = _("Order Items")
        ordering = ["id"]

    def __str__(self) -> str:
        return f"{self.quantity}x {self.product_name} [{self.sku}]"

    @property
    def line_total(self) -> Decimal:
        """Computed total for this line: unit_price × quantity."""
        return self.unit_price * self.quantity

    @classmethod
    def from_cart_item(
        cls,
        order: Order,
        variant: ProductVariant,
        quantity: int,
    ) -> "OrderItem":
        """
        Factory method: create an OrderItem from a cart entry.
        Snapshots current product/price data into the order.
        """
        return cls(
            order=order,
            variant=variant,
            product_name=variant.product.name,
            variant_description=variant.display_name,
            sku=variant.sku,
            unit_price=variant.price,
            quantity=quantity,
            printful_variant_id=variant.printful_variant_id,
            printify_variant_id=variant.printify_variant_id,
        )
