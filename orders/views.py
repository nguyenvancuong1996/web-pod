"""
Order views including checkout result pages and Stripe webhook endpoint.
"""

from __future__ import annotations

import logging

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from orders.models import Order, StripeWebhookEvent
from orders.tasks import process_stripe_webhook_task
from services.stripe_service import StripeManager, StripeWebhookError

logger = logging.getLogger(__name__)
SESSION_LAST_ORDER_KEY = "last_order_number"
SESSION_PENDING_ORDER_KEY = "pending_checkout_order_number"
TRACKING_STATUSES = [
    Order.Status.PAID,
    Order.Status.FULFILLING,
    Order.Status.SHIPPED,
    Order.Status.DELIVERED,
]


def _can_view_order(
    request: HttpRequest,
    order: Order,
    session_id: str = "",
) -> bool:
    """Authorize order page access for owner/staff/same checkout session."""

    if request.user.is_staff:
        return True
    if order.user_id and request.user.is_authenticated and request.user.pk == order.user_id:
        return True
    if request.session.get(SESSION_LAST_ORDER_KEY) == order.order_number:
        return True
    if request.session.get(SESSION_PENDING_ORDER_KEY) == order.order_number:
        return True
    if (
        session_id
        and order.stripe_checkout_session_id
        and session_id == order.stripe_checkout_session_id
    ):
        return True
    return False


def _build_timeline(order: Order) -> list[dict]:
    """Build ordered timeline for frontend progress rendering."""
    events = list(order.status_events.all())
    event_time_by_status: dict[str, object] = {}
    for event in events:
        event_time_by_status.setdefault(event.status, event.created_at)

    current_rank = TRACKING_STATUSES.index(order.status) if order.status in TRACKING_STATUSES else -1
    timeline: list[dict] = []
    for idx, status in enumerate(TRACKING_STATUSES):
        step_time = event_time_by_status.get(status)
        timeline.append(
            {
                "status": status,
                "label": dict(Order.Status.choices).get(status, status),
                "done": bool(step_time) or idx <= current_rank,
                "is_current": idx == current_rank,
                "time": step_time,
            }
        )
    return timeline


@require_GET
def checkout_success(request: HttpRequest) -> HttpResponse:
    """Render post-checkout success page."""

    order_number = request.GET.get("order_number", "").strip()
    session_id = request.GET.get("session_id", "").strip()
    order = None
    if order_number:
        order = (
            Order.objects.select_related("shipping_address")
            .prefetch_related("items", "status_events")
            .filter(order_number=order_number)
            .first()
        )
    if order and _can_view_order(request, order, session_id=session_id):
        request.session[SESSION_LAST_ORDER_KEY] = order.order_number
        request.session.pop(SESSION_PENDING_ORDER_KEY, None)
        request.session["cart"] = {}
        request.session.modified = True
    elif order:
        return render(request, "orders/order_forbidden.html", status=403)
    return render(
        request,
        "orders/checkout_success.html",
        {
            "order": order,
            "session_id": session_id,
            "timeline": _build_timeline(order) if order else [],
        },
    )


@require_GET
def order_detail(request: HttpRequest, order_number: str) -> HttpResponse:
    """Render purchased order detail page."""

    order = get_object_or_404(
        Order.objects.select_related("shipping_address", "user")
        .prefetch_related("items__variant__product", "status_events"),
        order_number=order_number,
    )

    if not _can_view_order(request, order):
        return render(request, "orders/order_forbidden.html", status=403)

    return render(
        request,
        "orders/order_detail.html",
        {
            "order": order,
            "timeline": _build_timeline(order),
        },
    )


@login_required(login_url="customer_auth:login")
@require_GET
def my_orders(request: HttpRequest) -> HttpResponse:
    """Render current user's purchased orders."""

    orders = (
        Order.objects.select_related("shipping_address")
        .prefetch_related("items")
        .filter(user=request.user)
        .order_by("-created_at")
    )
    return render(request, "orders/my_orders.html", {"orders": orders})


@require_GET
def checkout_cancel(request: HttpRequest) -> HttpResponse:
    """Render checkout canceled page."""

    order_number = request.GET.get("order_number", "").strip()
    order = None
    if order_number:
        order = Order.objects.filter(order_number=order_number).first()
    if order and not _can_view_order(request, order):
        return render(request, "orders/order_forbidden.html", status=403)
    if order:
        request.session.pop(SESSION_PENDING_ORDER_KEY, None)
        request.session.modified = True
    return render(request, "orders/checkout_cancel.html", {"order": order})


@csrf_exempt
@require_POST
def stripe_webhook(request: HttpRequest) -> HttpResponse:
    """
    Stripe webhook endpoint. Must be registered at:
    https://dashboard.stripe.com/webhooks

    Events handled (dispatched to Celery):
      - payment_intent.succeeded
      - checkout.session.completed
      - payment_intent.payment_failed
      - charge.refunded

    IMPORTANT: This view must return 200 quickly.
    All processing is delegated to Celery tasks.
    """
    payload: bytes = request.body
    sig_header: str = request.META.get("HTTP_STRIPE_SIGNATURE", "")

    try:
        event = StripeManager.verify_webhook(payload=payload, sig_header=sig_header)
    except StripeWebhookError as exc:
        logger.warning("Webhook verification failed: %s", exc)
        return HttpResponse(status=400, content=str(exc))

    webhook_event, created = StripeWebhookEvent.objects.get_or_create(
        event_id=event.event_id,
        defaults={"event_type": event.event_type},
    )
    if not created and webhook_event.processed:
        logger.info("Duplicate Stripe webhook ignored | id=%s", event.event_id)
        return JsonResponse({"status": "duplicate_ignored"}, status=200)

    # Dispatch to Celery — do NOT block this view
    try:
        process_stripe_webhook_task.apply_async(
            kwargs={
                "event_id": event.event_id,
                "event_type": event.event_type,
                "payment_intent_id": event.payment_intent_id,
                "session_id": event.session_id,
                "metadata": event.metadata,
            },
            queue="default",
        )
    except Exception as exc:
        StripeWebhookEvent.objects.filter(pk=webhook_event.pk).update(
            error_message=f"Failed to enqueue webhook task: {exc}"
        )
        logger.exception("Failed to enqueue Stripe webhook task | id=%s", event.event_id)
        return JsonResponse({"status": "enqueue_failed"}, status=500)

    logger.info("Stripe webhook accepted | type=%s | id=%s", event.event_type, event.event_id)

    # Stripe requires a 200 response within 30 seconds
    return JsonResponse({"status": "accepted"}, status=200)
