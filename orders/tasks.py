"""
orders/tasks.py

Celery async tasks for order fulfillment.
These tasks run in the background after Stripe webhook confirms payment.

Task Flow:
  Stripe Webhook (payment_intent.succeeded)
      │
      ▼
  orders.views.stripe_webhook (View)
      │  order.mark_as_paid(pi_id)
      ▼
  fulfill_order_task.delay(order_id)   ← Queued on 'fulfillment' queue
      │
      ▼
  PrintfulManager.create_order(order)  ← Async, ~2-5 seconds
      │
      ▼
  order.mark_as_fulfilling(...)
      │
      ▼
  notify_customer_task.delay(order_id) ← Send confirmation email
"""

from __future__ import annotations

import logging
from typing import Optional

from celery import shared_task
from celery.exceptions import MaxRetriesExceededError
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.template.loader import render_to_string

logger = logging.getLogger(__name__)


def _is_auto_fulfillment_enabled() -> bool:
    """Read active fulfillment setting from DB; default to enabled."""
    try:
        from orders.models import FulfillmentSetting

        active = FulfillmentSetting.objects.filter(is_active=True).order_by("-updated_at").first()
        if active is None:
            return True
        return bool(active.auto_submit_on_paid)
    except Exception:
        return True


# ============================================================
# Task: Fulfill Order via POD Provider
# ============================================================

@shared_task(
    bind=True,
    queue="fulfillment",
    max_retries=3,
    default_retry_delay=60,      # Retry after 60 seconds
    autoretry_for=(Exception,),  # Auto retry on any exception
    retry_backoff=True,          # Exponential backoff: 60s → 120s → 240s
    retry_backoff_max=600,       # Max backoff: 10 minutes
    retry_jitter=True,           # Add random jitter to prevent thundering herd
    acks_late=True,              # Re-queue if worker dies before completing
    name="orders.tasks.fulfill_order_task",
)
def fulfill_order_task(
    self,
    order_id: int,
    provider_name: Optional[str] = None,
) -> dict:
    """
    Submit a paid order to the POD fulfillment provider (Printful/Printify).
    Called immediately after Stripe payment confirmation.

    Args:
        order_id: Primary key of the orders.models.Order instance
        provider_name: Optional provider override ("printful"|"printify")

    Returns:
        Dict with fulfillment result summary

    Retry Strategy:
        - Auto-retries on any exception (network error, API rate limit, etc.)
        - Max 3 retries with exponential backoff
        - Task is re-queued if worker crashes (acks_late=True)
    """
    from orders.models import Order
    from services.pod_service import PODServiceFactory, PrintfulAPIError, PrintifyAPIError

    logger.info(
        "fulfill_order_task started | order_id=%s | provider_override=%s | attempt=%s/%s",
        order_id,
        provider_name or "",
        self.request.retries + 1,
        self.max_retries + 1,
    )

    try:
        with transaction.atomic():
            # Lock the order row so only one worker can reach provider side effects.
            try:
                order = (
                    Order.objects.select_for_update()
                    .select_related("shipping_address")
                    .prefetch_related("items__variant__product")
                    .get(pk=order_id)
                )
            except Order.DoesNotExist:
                logger.error("fulfill_order_task: Order %s not found — aborting", order_id)
                return {"status": "error", "reason": "Order not found"}

            # Guard: only process PAID orders
            if order.status != Order.Status.PAID:
                logger.warning(
                    "fulfill_order_task: Order %s status is '%s', expected 'paid' — skipping",
                    order.order_number, order.status,
                )
                return {"status": "skipped", "reason": f"Wrong status: {order.status}"}

            # Guard: check shipping address exists
            if not hasattr(order, "shipping_address"):
                logger.error(
                    "fulfill_order_task: Order %s has no shipping address — aborting",
                    order.order_number,
                )
                return {"status": "error", "reason": "Missing shipping address"}

            # Provider side-effect is executed while holding row lock.
            provider = PODServiceFactory.get_provider(provider_name=provider_name)
            result = provider.create_order(order)

            transitioned = order.mark_as_fulfilling(
                provider=result.provider,
                provider_order_id=result.external_order_id,
            )
            if not transitioned:
                logger.warning(
                    "fulfill_order_task: Order %s already transitioned by another worker",
                    order.order_number,
                )
                return {
                    "status": "skipped_duplicate",
                    "order_number": order.order_number,
                }

    except (PrintfulAPIError, PrintifyAPIError) as exc:
        logger.error(
            "fulfill_order_task: POD API error for order %s: %s",
            order.order_number, exc,
        )
        try:
            # Celery will retry with backoff
            raise self.retry(exc=exc)
        except MaxRetriesExceededError:
            logger.critical(
                "fulfill_order_task: Max retries exceeded for order %s. "
                "Manual intervention required!",
                order.order_number,
            )
            _notify_admin_fulfillment_failed(order, str(exc))
            return {
                "status": "failed",
                "order_number": order.order_number,
                "reason": str(exc),
            }

    logger.info(
        "fulfill_order_task complete | order=%s | provider=%s | provider_id=%s | status=%s",
        order.order_number, result.provider, result.external_order_id, result.status,
    )

    # 6. Trigger customer notification email (async, separate queue)
    notify_customer_order_confirmed_task.delay(order_id=order_id)

    return {
        "status": "success",
        "order_number": order.order_number,
        "provider": result.provider,
        "provider_order_id": result.external_order_id,
        "fulfillment_status": result.status,
    }


# ============================================================
# Task: Handle Stripe Webhook Event
# ============================================================

@shared_task(
    bind=True,
    queue="default",
    max_retries=3,
    default_retry_delay=30,
    autoretry_for=(Exception,),
    retry_backoff=True,
    acks_late=True,
    name="orders.tasks.process_stripe_webhook_task",
)
def process_stripe_webhook_task(
    self,
    event_id: str,
    event_type: str,
    payment_intent_id: Optional[str],
    session_id: Optional[str],
    metadata: dict,
) -> dict:
    """
    Process a verified Stripe webhook event.
    Called from the webhook view after signature verification.

    Handles:
      - payment_intent.succeeded → mark order paid, queue fulfillment
      - checkout.session.completed → same flow via Checkout Session
      - payment_intent.payment_failed → mark order as payment_failed

    Args:
        event_type: Stripe event type string
        payment_intent_id: Stripe PaymentIntent ID (if applicable)
        session_id: Stripe Session ID (if applicable)
        metadata: Event metadata dict from Stripe
    """
    from orders.models import (
        InventoryReservationError,
        Order,
        StripeWebhookEvent,
    )

    logger.info(
        "process_stripe_webhook_task | id=%s | type=%s | pi=%s",
        event_id, event_type, payment_intent_id,
    )

    try:
        with transaction.atomic():
            webhook_event, _ = StripeWebhookEvent.objects.select_for_update().get_or_create(
                event_id=event_id,
                defaults={"event_type": event_type},
            )

            if webhook_event.processed:
                return {"status": "duplicate_ignored", "event_id": event_id}

            order: Optional[Order] = None
            result: dict = {"status": "unhandled_event", "event_type": event_type}

            # --- Payment succeeded (PaymentIntent flow) ---
            if event_type == "payment_intent.succeeded":
                order = _get_order_from_metadata_or_pi(metadata, payment_intent_id)
                if order:
                    transitioned = order.mark_as_paid(payment_intent_id=payment_intent_id or "")
                    transaction.on_commit(
                        lambda order_id=order.pk: notify_customer_payment_success_task.apply_async(
                            kwargs={"order_id": order_id},
                            queue="default",
                        )
                    )
                    try:
                        deducted = order.deduct_inventory_once()
                    except InventoryReservationError as exc:
                        logger.error(
                            "Inventory reservation failed | order=%s | reason=%s",
                            order.order_number,
                            exc,
                        )
                        result = {
                            "status": "paid_inventory_error",
                            "order": order.order_number,
                            "reason": str(exc),
                        }
                    else:
                        auto_enabled = _is_auto_fulfillment_enabled()
                        if order.status == Order.Status.PAID and auto_enabled:
                            transaction.on_commit(
                                lambda order_id=order.pk: fulfill_order_task.apply_async(
                                    kwargs={"order_id": order_id},
                                    queue="fulfillment",
                                    countdown=5,
                                )
                            )
                        result = {
                            "status": (
                                "queued_fulfillment"
                                if order.status == Order.Status.PAID and auto_enabled
                                else "paid_waiting_manual_fulfillment"
                                if order.status == Order.Status.PAID
                                else "already_transitioned"
                            ),
                            "order": order.order_number,
                            "transitioned": transitioned,
                            "inventory_deducted": deducted,
                        }

            # --- Checkout Session completed ---
            elif event_type == "checkout.session.completed":
                order_number = metadata.get("order_number")
                if order_number:
                    try:
                        order = Order.objects.get(order_number=order_number)
                        transitioned = order.mark_as_paid(
                            payment_intent_id=payment_intent_id or ""
                        )
                        transaction.on_commit(
                            lambda order_id=order.pk: notify_customer_payment_success_task.apply_async(
                                kwargs={"order_id": order_id},
                                queue="default",
                            )
                        )
                        try:
                            deducted = order.deduct_inventory_once()
                        except InventoryReservationError as exc:
                            logger.error(
                                "Inventory reservation failed | order=%s | reason=%s",
                                order.order_number,
                                exc,
                            )
                            result = {
                                "status": "paid_inventory_error",
                                "order": order.order_number,
                                "reason": str(exc),
                            }
                        else:
                            auto_enabled = _is_auto_fulfillment_enabled()
                            if order.status == Order.Status.PAID and auto_enabled:
                                transaction.on_commit(
                                    lambda order_id=order.pk: fulfill_order_task.apply_async(
                                        kwargs={"order_id": order_id},
                                        queue="fulfillment",
                                        countdown=5,
                                    )
                                )
                            result = {
                                "status": (
                                    "queued_fulfillment"
                                    if order.status == Order.Status.PAID and auto_enabled
                                    else "paid_waiting_manual_fulfillment"
                                    if order.status == Order.Status.PAID
                                    else "already_transitioned"
                                ),
                                "order": order.order_number,
                                "transitioned": transitioned,
                                "inventory_deducted": deducted,
                            }
                    except Order.DoesNotExist:
                        logger.error(
                            "Webhook: Order '%s' not found for session %s",
                            order_number, session_id,
                        )

            # --- Payment failed ---
            elif event_type == "payment_intent.payment_failed":
                order = _get_order_from_metadata_or_pi(metadata, payment_intent_id)
                if order and order.status == Order.Status.PENDING:
                    order.status = Order.Status.PAYMENT_FAILED
                    order.save(update_fields=["status", "updated_at"])
                    logger.info(
                        "Order %s marked as payment_failed | pi=%s",
                        order.order_number, payment_intent_id,
                    )
                    result = {"status": "payment_failed", "order": order.order_number}

            # --- Refund processed ---
            elif event_type == "charge.refunded":
                logger.info("Charge refunded | pi=%s", payment_intent_id)
                order = _get_order_from_metadata_or_pi(metadata, payment_intent_id)
                if order:
                    order.status = Order.Status.REFUNDED
                    order.save(update_fields=["status", "updated_at"])
                result = {"status": "refund_noted"}

            webhook_event.mark_processed(order=order)
            return result

    except Exception as exc:
        StripeWebhookEvent.objects.filter(event_id=event_id).update(
            error_message=f"Task processing error: {exc}"
        )
        raise


# ============================================================
# Task: Send Order Confirmation Email
# ============================================================

@shared_task(
    bind=True,
    queue="default",
    max_retries=3,
    default_retry_delay=30,
    autoretry_for=(Exception,),
    name="orders.tasks.notify_customer_order_confirmed_task",
)
def notify_customer_order_confirmed_task(self, order_id: int) -> dict:
    """
    Send an order confirmation email to the customer.
    Triggered after successful fulfillment submission.

    Args:
        order_id: Primary key of the Order instance
    """
    from orders.models import Order

    try:
        order = Order.objects.select_related("shipping_address").prefetch_related(
            "items"
        ).get(pk=order_id)
    except Order.DoesNotExist:
        logger.error("notify_customer_task: Order %s not found", order_id)
        return {"status": "error", "reason": "Order not found"}

    subject = f"✅ Your order #{order.order_number} is confirmed!"

    # Render email from template (to be created in Phase 5)
    try:
        html_message = render_to_string(
            "emails/order_confirmation.html",
            {"order": order},
        )
        plain_message = render_to_string(
            "emails/order_confirmation.txt",
            {"order": order},
        )
    except Exception:
        # Fallback to plain text if templates don't exist yet
        html_message = None
        plain_message = (
            f"Thank you for your order #{order.order_number}!\n"
            f"Total: ${order.total:.2f}\n"
            f"We'll send tracking info once your order ships."
        )

    try:
        send_mail(
            subject=subject,
            message=plain_message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[order.email],
            html_message=html_message,
            fail_silently=False,
        )
        logger.info(
            "Order confirmation email sent | order=%s | to=%s",
            order.order_number, order.email,
        )
        return {"status": "sent", "to": order.email}

    except Exception as exc:
        logger.error(
            "Failed to send order confirmation email for order %s: %s",
            order.order_number, exc,
        )
        raise self.retry(exc=exc)


@shared_task(
    bind=True,
    queue="default",
    max_retries=3,
    default_retry_delay=30,
    autoretry_for=(Exception,),
    name="orders.tasks.notify_customer_payment_success_task",
)
def notify_customer_payment_success_task(self, order_id: int) -> dict:
    """Send payment-success email exactly once per order."""
    from customer_auth.models import CustomerProfile
    from orders.models import Order

    try:
        order = Order.objects.get(pk=order_id)
    except Order.DoesNotExist:
        return {"status": "error", "reason": "Order not found"}

    if not order.mark_payment_confirmation_email_sent():
        return {"status": "skipped_duplicate"}

    if order.user_id:
        profile = CustomerProfile.objects.filter(user_id=order.user_id).first()
        if profile and not profile.email_order_updates:
            return {"status": "skipped_by_preference"}

    subject = f"Thanh toán thành công cho đơn #{order.order_number}"
    plain_message = (
        f"Xin chào,\n\n"
        f"Chúng tôi đã nhận thanh toán thành công cho đơn {order.order_number}.\n"
        f"Tổng thanh toán: ${order.total:.2f}\n"
        f"Trạng thái hiện tại: {order.get_status_display()}\n\n"
        "Bạn có thể theo dõi đơn hàng trong mục Don hang da mua.\n"
    )

    try:
        send_mail(
            subject=subject,
            message=plain_message,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[order.email],
            fail_silently=False,
        )
        logger.info("Payment success email sent | order=%s", order.order_number)
        return {"status": "sent"}
    except Exception as exc:
        # allow retry, and keep sent_at flag to prevent duplicate send after successful send.
        # Since send failed, rollback sent flag for another retry attempt.
        Order.objects.filter(pk=order.pk).update(payment_confirmed_email_sent_at=None)
        raise self.retry(exc=exc)


# ============================================================
# Task: Sync Order Status from POD Provider
# ============================================================

@shared_task(
    queue="default",
    name="orders.tasks.sync_fulfilling_orders_task",
)
def sync_fulfilling_orders_task(batch_size: int = 200) -> dict:
    """
    Periodic dispatcher:
    - Find orders currently in FULFILLING
    - Queue one sync_pod_order_status_task per order
    """
    from orders.models import Order

    order_ids = list(
        Order.objects.filter(status=Order.Status.FULFILLING)
        .values_list("id", flat=True)[:batch_size]
    )
    for order_id in order_ids:
        sync_pod_order_status_task.apply_async(
            kwargs={"order_id": int(order_id)},
            queue="default",
        )
    return {"status": "queued", "count": len(order_ids)}


@shared_task(
    queue="default",
    name="orders.tasks.sync_pod_order_status_task",
)
def sync_pod_order_status_task(order_id: int) -> dict:
    """
    Periodic task: check POD provider for order status updates.
    Useful for detecting shipments and updating tracking info.
    Can be scheduled with Celery Beat.

    Args:
        order_id: Primary key of the Order instance
    """
    from orders.models import Order
    from services.pod_service import PODServiceFactory

    try:
        order = Order.objects.get(pk=order_id)
    except Order.DoesNotExist:
        return {"status": "error", "reason": "Order not found"}

    if order.status not in {Order.Status.FULFILLING}:
        return {"status": "skipped", "reason": f"Status is '{order.status}', not 'fulfilling'"}

    provider_name = (order.fulfillment_provider or "").strip().lower()
    if provider_name:
        provider = PODServiceFactory.get_provider(provider_name=provider_name)
    else:
        provider = PODServiceFactory.get_provider()
        provider_name = ""

    # Get external order id tied to the order's provider to avoid provider drift.
    external_id = order.get_provider_order_id(provider_name)
    if not external_id:
        return {"status": "error", "reason": "No external order ID"}

    pod_data = provider.get_order_status(external_id)

    # Check if order has shipped
    shipments = pod_data.get("shipments", [])
    if shipments:
        first_shipment = shipments[0]
        tracking_number = first_shipment.get("tracking_number", "")
        tracking_url = first_shipment.get("tracking_url", "")
        carrier = first_shipment.get("service", "")

        if tracking_number and order.status != Order.Status.SHIPPED:
            order.mark_as_shipped(
                tracking_number=tracking_number,
                tracking_url=tracking_url,
                carrier=carrier,
            )
            logger.info(
                "Order %s marked as shipped | tracking=%s",
                order.order_number, tracking_number,
            )
            return {
                "status": "shipped",
                "order": order.order_number,
                "tracking": tracking_number,
            }

    return {"status": "no_update", "pod_status": pod_data.get("status")}


@shared_task(
    bind=True,
    queue="fulfillment",
    max_retries=3,
    default_retry_delay=30,
    autoretry_for=(Exception,),
    retry_backoff=True,
    retry_jitter=True,
    name="orders.tasks.submit_flashship_submission_task",
)
def submit_flashship_submission_task(self, submission_id: int) -> dict:
    """Send one prepared fulfillment submission payload to Flashship API."""
    from orders.models import FulfillmentSubmission, Order
    from services.flashship_service import FlashshipManager, FlashshipServiceError

    try:
        with transaction.atomic():
            submission = (
                FulfillmentSubmission.objects.select_for_update()
                .select_related("order")
                .get(pk=submission_id)
            )
            if submission.status == FulfillmentSubmission.Status.SENT:
                return {"status": "skipped_already_sent"}

            submission.mark_queued()
            order = submission.order
    except FulfillmentSubmission.DoesNotExist:
        return {"status": "error", "reason": "Submission not found"}

    manager = FlashshipManager()
    try:
        result = manager.submit_payload(submission.payload)
    except FlashshipServiceError as exc:
        FulfillmentSubmission.objects.filter(pk=submission_id).update(
            status=FulfillmentSubmission.Status.FAILED,
            error_message=str(exc),
        )
        raise self.retry(exc=exc)

    with transaction.atomic():
        submission = (
            FulfillmentSubmission.objects.select_for_update()
            .select_related("order")
            .get(pk=submission_id)
        )
        if submission.status == FulfillmentSubmission.Status.SENT:
            return {"status": "skipped_duplicate_after_retry"}

        submission.mark_sent(
            external_submission_id=result.external_submission_id,
            response_payload=result.raw_response,
        )
        order = submission.order
        transitioned = order.mark_as_fulfilling(
            provider="flashship",
            provider_order_id=result.external_submission_id,
        )
        if not transitioned:
            # Order may already be fulfilling/shipped by another process; still keep SENT.
            logger.info(
                "Flashship submission sent but order already transitioned | order=%s | submission=%s",
                order.order_number,
                submission.pk,
            )

    return {
        "status": "sent",
        "submission_id": submission_id,
        "order_number": order.order_number,
        "external_submission_id": result.external_submission_id,
    }


# ============================================================
# Private Helper Functions
# ============================================================

def _get_order_from_metadata_or_pi(
    metadata: dict,
    payment_intent_id: Optional[str],
) -> Optional[object]:
    """
    Attempt to find an Order by:
    1. metadata['order_id'] (order_number)
    2. stripe_payment_intent_id field
    """
    from orders.models import Order

    # Try metadata first (most reliable)
    order_number = metadata.get("order_id") or metadata.get("order_number")
    if order_number:
        try:
            return Order.objects.get(order_number=order_number)
        except Order.DoesNotExist:
            logger.warning("Order not found by order_number=%s", order_number)

    # Fallback: search by payment intent ID
    if payment_intent_id:
        try:
            return Order.objects.get(stripe_payment_intent_id=payment_intent_id)
        except Order.DoesNotExist:
            logger.warning("Order not found by pi=%s", payment_intent_id)

    return None


def _notify_admin_fulfillment_failed(order: object, reason: str) -> None:
    """Send urgent email to admin when fulfillment fails after max retries."""
    try:
        send_mail(
            subject=f"🚨 Fulfillment FAILED: Order #{order.order_number}",
            message=(
                f"Order #{order.order_number} failed to fulfill after max retries.\n"
                f"Reason: {reason}\n"
                f"Order total: ${order.total:.2f}\n"
                f"Customer: {order.email}\n\n"
                f"Please manually fulfill this order."
            ),
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[settings.DEFAULT_FROM_EMAIL],
            fail_silently=True,
        )
    except Exception as exc:
        logger.error("Failed to send admin failure notification: %s", exc)
