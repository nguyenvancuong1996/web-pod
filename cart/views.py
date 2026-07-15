"""
Cart pages + HTMX endpoints.
"""

from __future__ import annotations
from typing import Any

from django.conf import settings
from django.contrib import messages
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST

from orders.models import (
    FulfillmentSetting,
    InventoryReservationError,
    Order,
    OrderItem,
    ShippingAddress,
)
from orders.tasks import fulfill_order_task, notify_customer_payment_success_task
from products.models import ProductVariant
from services.stripe_service import StripeManager, StripeServiceError

from .services import (
    cart_count,
    compute_cart_subtotal,
    get_session_cart,
    resolve_cart_lines,
    save_session_cart,
)
from .shipping import quote_shipping

PAYMENT_METHOD_STRIPE = "stripe"
SESSION_LAST_ORDER_KEY = "last_order_number"
SESSION_PENDING_ORDER_KEY = "pending_checkout_order_number"


def _checkout_context(
    request: HttpRequest,
    country_code: str | None = None,
    state_code: str | None = None,
) -> dict[str, Any]:
    """Build checkout/cart context with resolved lines and totals."""

    lines = resolve_cart_lines(request)
    subtotal = compute_cart_subtotal(lines)
    selected_country = (country_code or request.GET.get("country") or "US").strip().upper()
    selected_state = (state_code or request.GET.get("state") or "").strip().upper()
    shipping_quote = quote_shipping(
        lines=lines,
        country_code=selected_country,
        state_code=selected_state,
    )
    shipping_cost = shipping_quote.amount
    total = subtotal + shipping_cost
    return {
        "cart_lines": lines,
        "subtotal": subtotal,
        "shipping_cost": shipping_cost,
        "total": total,
        "item_count": sum(line.quantity for line in lines),
        "shipping_zone_label": shipping_quote.zone_label,
        "shipping_country": shipping_quote.country_code,
        "shipping_state": shipping_quote.state_code,
    }


@require_GET
def cart_detail(request: HttpRequest) -> HttpResponse:
    """Render cart page."""

    return render(request, "cart/detail.html", _checkout_context(request))


@require_POST
def hx_post_add_to_cart(request: HttpRequest) -> HttpResponse:
    """
    HTMX endpoint to add a selected variant to the session cart.
    Returns OOB fragment to update cart count in header without reload.
    """

    variant_id = request.POST.get("variant_id")
    quantity_raw = request.POST.get("quantity", "1")
    quantity = max(int(quantity_raw), 1) if quantity_raw.isdigit() else 1

    if not variant_id:
        return render(
            request,
            "cart/partials/add_to_cart_result.html",
            {
                "status": "error",
                "message": "Missing variant.",
                "cart_count": cart_count(get_session_cart(request)),
            },
            status=400,
        )

    variant = get_object_or_404(
        ProductVariant.objects.select_related("product"),
        pk=variant_id,
        is_active=True,
    )

    if not variant.is_available:
        return render(
            request,
            "cart/partials/add_to_cart_result.html",
            {
                "status": "error",
                "message": "Variant is out of stock.",
                "cart_count": cart_count(get_session_cart(request)),
            },
            status=400,
        )

    cart = get_session_cart(request)
    key = str(variant.pk)
    existing_quantity = int(cart.get(key, {}).get("quantity", 0))
    new_quantity = existing_quantity + quantity

    if variant.stock != -1 and new_quantity > variant.stock:
        new_quantity = variant.stock

    cart[key] = {
        "variant_id": variant.pk,
        "product_id": variant.product_id,
        "product_name": variant.product.name,
        "variant_name": variant.display_name,
        "sku": variant.sku,
        "price": str(variant.price),
        "quantity": new_quantity,
        "image_url": variant.variant_image.url if variant.variant_image else "",
    }
    save_session_cart(request, cart)

    return render(
        request,
        "cart/partials/add_to_cart_result.html",
        {
            "status": "success",
            "message": "Added to cart.",
            "cart_count": cart_count(cart),
        },
    )


@require_POST
def buy_now_from_detail(request: HttpRequest) -> HttpResponse:
    """
    Buy-now action from product detail:
    - Replace current cart with selected variant/quantity
    - Redirect directly to checkout
    """

    variant_id = request.POST.get("variant_id")
    quantity_raw = request.POST.get("quantity", "1")
    quantity = max(int(quantity_raw), 1) if quantity_raw.isdigit() else 1

    if not variant_id:
        messages.error(request, "Vui lòng chọn biến thể trước khi mua ngay.")
        referer = request.META.get("HTTP_REFERER")
        if referer:
            return redirect(referer)
        return redirect("products:catalog")

    variant = get_object_or_404(
        ProductVariant.objects.select_related("product"),
        pk=variant_id,
        is_active=True,
    )

    if not variant.is_available:
        messages.error(request, "Biến thể đã chọn hiện không còn hàng.")
        return redirect(variant.product.get_absolute_url())

    if variant.stock != -1:
        quantity = min(quantity, variant.stock)

    cart = {
        str(variant.pk): {
            "variant_id": variant.pk,
            "product_id": variant.product_id,
            "product_name": variant.product.name,
            "variant_name": variant.display_name,
            "sku": variant.sku,
            "price": str(variant.price),
            "quantity": quantity,
            "image_url": variant.variant_image.url if variant.variant_image else "",
        }
    }
    save_session_cart(request, cart)
    return redirect("cart:checkout")


@require_POST
def cart_update_item(request: HttpRequest) -> HttpResponse:
    """Update quantity for one variant in cart."""

    variant_id = request.POST.get("variant_id", "")
    quantity_raw = request.POST.get("quantity", "1")
    if not variant_id.isdigit():
        return redirect("cart:detail")
    quantity = max(int(quantity_raw), 1) if quantity_raw.isdigit() else 1

    cart = get_session_cart(request)
    key = str(int(variant_id))
    if key in cart:
        variant = ProductVariant.objects.filter(pk=int(variant_id), is_active=True).first()
        if variant and variant.stock != -1:
            quantity = min(quantity, variant.stock)
        cart[key]["quantity"] = quantity
        save_session_cart(request, cart)
    return redirect("cart:detail")


@require_POST
def cart_remove_item(request: HttpRequest) -> HttpResponse:
    """Remove one variant line from cart."""

    variant_id = request.POST.get("variant_id", "")
    if not variant_id.isdigit():
        return redirect("cart:detail")
    cart = get_session_cart(request)
    cart.pop(str(int(variant_id)), None)
    save_session_cart(request, cart)
    return redirect("cart:detail")


@require_GET
def checkout_page(request: HttpRequest) -> HttpResponse:
    """Render checkout form."""

    context = _checkout_context(request)
    if not context["cart_lines"]:
        messages.warning(request, "Giỏ hàng đang trống.")
        return redirect("products:catalog")
    return render(request, "cart/checkout.html", context)


@require_POST
def checkout_submit(request: HttpRequest) -> HttpResponse:
    """Create order and route payment by method."""

    context = _checkout_context(
        request,
        country_code=request.POST.get("country", "US"),
        state_code=request.POST.get("state", ""),
    )
    if not context["cart_lines"]:
        messages.error(request, "Giỏ hàng đang trống.")
        return redirect("cart:detail")

    email = request.POST.get("email", "").strip()
    full_name = request.POST.get("full_name", "").strip()
    phone = request.POST.get("phone", "").strip()
    address_line1 = request.POST.get("address_line1", "").strip()
    address_line2 = request.POST.get("address_line2", "").strip()
    city = request.POST.get("city", "").strip()
    state = request.POST.get("state", "").strip()
    postal_code = request.POST.get("postal_code", "").strip()
    country = request.POST.get("country", "US").strip().upper()
    notes = request.POST.get("notes", "").strip()
    payment_method = request.POST.get("payment_method", PAYMENT_METHOD_STRIPE).strip()

    required_fields = [email, full_name, phone, address_line1, city, state, postal_code, country]
    if any(not value for value in required_fields):
        context["checkout_error"] = "Vui lòng nhập đầy đủ thông tin bắt buộc."
        return render(request, "cart/checkout.html", context, status=400)

    if payment_method != PAYMENT_METHOD_STRIPE:
        context["checkout_error"] = "Hệ thống chỉ hỗ trợ thanh toán trước qua Stripe."
        return render(request, "cart/checkout.html", context, status=400)

    for line in context["cart_lines"]:
        if line.variant.stock != -1 and line.quantity > line.variant.stock:
            context["checkout_error"] = (
                f"Sản phẩm {line.variant.product.name} không đủ tồn kho."
            )
            return render(request, "cart/checkout.html", context, status=400)

    shipping_quote = quote_shipping(
        lines=context["cart_lines"],
        country_code=country,
        state_code=state,
    )

    with transaction.atomic():
        order = Order.objects.create(
            user=request.user if request.user.is_authenticated else None,
            email=email,
            payment_method=Order.PaymentMethod.STRIPE,
            notes=(
                f"{notes}\n[Shipping] zone={shipping_quote.zone_label} "
                f"country={shipping_quote.country_code} state={shipping_quote.state_code}"
            ).strip(),
            shipping_cost=shipping_quote.amount,
        )
        order_items: list[OrderItem] = []
        for line in context["cart_lines"]:
            order_items.append(
                OrderItem.from_cart_item(
                    order=order,
                    variant=line.variant,
                    quantity=line.quantity,
                )
            )
        OrderItem.objects.bulk_create(order_items)
        order.recalculate_subtotal()

        ShippingAddress.objects.create(
            order=order,
            full_name=full_name,
            email=email,
            phone=phone,
            address_line1=address_line1,
            address_line2=address_line2,
            city=city,
            state=state,
            postal_code=postal_code,
            country=country[:2],
        )

    offline_payment_mode = settings.ENABLE_LOCAL_FAKE_PAYMENT or (
        settings.IS_LOCAL_ENV and settings.DEBUG and not settings.STRIPE_SECRET_KEY
    )
    if offline_payment_mode:
        try:
            transitioned = order.mark_as_paid(
                payment_intent_id=f"offline_pi_{order.order_number}"
            )
            order.deduct_inventory_once()
        except InventoryReservationError as exc:
            Order.objects.filter(pk=order.pk).update(
                status=Order.Status.PAYMENT_FAILED,
                notes=(order.notes + f"\n[OFFLINE PAYMENT ERROR] {exc}").strip(),
            )
            context["checkout_error"] = f"Thanh toán giả lập thất bại: {exc}"
            return render(request, "cart/checkout.html", context, status=409)

        request.session["cart"] = {}
        request.session[SESSION_LAST_ORDER_KEY] = order.order_number
        request.session.pop(SESSION_PENDING_ORDER_KEY, None)
        request.session.modified = True
        if transitioned:
            try:
                notify_customer_payment_success_task.apply_async(
                    kwargs={"order_id": order.pk},
                    queue="default",
                    countdown=1,
                )
                active_fulfillment = (
                    FulfillmentSetting.objects.filter(is_active=True)
                    .order_by("-updated_at")
                    .first()
                )
                auto_submit_on_paid = (
                    active_fulfillment.auto_submit_on_paid
                    if active_fulfillment is not None
                    else True
                )
                if auto_submit_on_paid:
                    fulfill_order_task.apply_async(
                        kwargs={"order_id": order.pk},
                        queue="fulfillment",
                        countdown=1,
                    )
            except Exception as exc:
                Order.objects.filter(pk=order.pk).update(
                    notes=(order.notes + f"\n[OFFLINE FULFILLMENT ENQUEUE ERROR] {exc}").strip(),
                )
        messages.success(
            request,
            (
                "Thanh toán giả lập thành công (offline). "
                if transitioned
                else "Đơn hàng đã được xử lý trước đó. "
            )
            + f"Mã đơn: {order.order_number}",
        )
        return redirect(
            f"{reverse('orders:checkout_success')}?order_number={order.order_number}&session_id=offline"
        )

    try:
        checkout_session = StripeManager.create_checkout_session(
            line_items=StripeManager.build_line_items_from_order(order),
            order_number=order.order_number,
            customer_email=order.email,
            success_url=(
                request.build_absolute_uri(reverse("orders:checkout_success"))
                + f"?order_number={order.order_number}&session_id={{CHECKOUT_SESSION_ID}}"
            ),
            cancel_url=(
                request.build_absolute_uri(reverse("orders:checkout_cancel"))
                + f"?order_number={order.order_number}"
            ),
            metadata={"order_id": order.order_number},
        )
    except StripeServiceError as exc:
        messages.error(request, f"Không thể khởi tạo thanh toán Stripe: {exc}")
        return redirect("cart:checkout")

    Order.objects.filter(pk=order.pk).update(
        stripe_checkout_session_id=checkout_session.session_id
    )
    request.session[SESSION_PENDING_ORDER_KEY] = order.order_number
    request.session.modified = True
    return redirect(checkout_session.checkout_url)


@require_GET
def cart_count_badge(request: HttpRequest) -> HttpResponse:
    """Return header cart count partial."""

    cart = get_session_cart(request)
    return render(
        request,
        "cart/partials/cart_count_badge.html",
        {"cart_count": cart_count(cart)},
    )
