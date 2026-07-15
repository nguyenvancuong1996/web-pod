"""
orders/admin.py

Django admin configuration for Orders using django-unfold theme.
Features:
  - Color-coded status badges
  - OrderItem TabularInline with line totals
  - Shipping address StackedInline
  - Quick action buttons (mark paid, mark shipped)
  - Fulfillment tracking links
"""

from datetime import datetime
from urllib.parse import urlencode

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Q
from django.core.files.storage import default_storage
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone
from django.utils.text import get_valid_filename
from openpyxl import Workbook
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline, StackedInline
from unfold.decorators import display

from .models import (
    FulfillmentSetting,
    FulfillmentSubmission,
    Order,
    OrderItem,
    OrderStatusEvent,
    ShippingAddress,
    StripeWebhookEvent,
)
from .tasks import fulfill_order_task, submit_flashship_submission_task


# ============================================================
# Inlines
# ============================================================

class OrderItemInline(TabularInline):
    model = OrderItem
    extra = 0
    readonly_fields = [
        "product_name",
        "variant_description",
        "sku",
        "unit_price",
        "quantity",
        "_line_total",
        "printful_variant_id",
    ]
    fields = [
        "product_name",
        "variant_description",
        "sku",
        "unit_price",
        "quantity",
        "_line_total",
    ]
    can_delete = False

    @display(description=_("Line Total"))
    def _line_total(self, obj: OrderItem) -> str:
        return format_html(
            '<strong>${}</strong>',
            f"{obj.line_total:.2f}",
        )


class ShippingAddressInline(StackedInline):
    model = ShippingAddress
    can_delete = False
    extra = 0
    readonly_fields = ["full_name", "email", "phone", "country"]
    fieldsets = [
        (None, {
            "fields": [
                ("full_name", "email"),
                "phone",
                "address_line1",
                "address_line2",
                ("city", "state", "postal_code"),
                "country",
            ]
        }),
    ]


class OrderStatusEventInline(TabularInline):
    model = OrderStatusEvent
    extra = 0
    can_delete = False
    readonly_fields = ["status", "note", "created_at"]
    fields = ["status", "note", "created_at"]


# ============================================================
# Order Admin
# ============================================================

# Status badge color map
_STATUS_COLORS: dict[str, tuple[str, str]] = {
    Order.Status.PENDING:         ("#fef9c3", "#854d0e"),   # yellow
    Order.Status.PAYMENT_FAILED:  ("#fee2e2", "#991b1b"),   # red
    Order.Status.PAID:            ("#dbeafe", "#1e40af"),   # blue
    Order.Status.FULFILLING:      ("#ede9fe", "#5b21b6"),   # purple
    Order.Status.SHIPPED:         ("#e0e7ff", "#3730a3"),   # indigo
    Order.Status.DELIVERED:       ("#d1fae5", "#065f46"),   # green
    Order.Status.CANCELLED:       ("#f3f4f6", "#374151"),   # gray
    Order.Status.REFUNDED:        ("#ffedd5", "#9a3412"),   # orange
}


@admin.register(Order)
class OrderAdmin(ModelAdmin):
    change_list_template = "admin/orders/order/change_list.html"
    list_display = [
        "order_number",
        "email",
        "payment_method",
        "_status_badge",
        "_total_display",
        "_fulfillment_provider",
        "tracking_number",
        "created_at",
    ]
    list_filter = ["status", "payment_method", "fulfillment_provider", "created_at"]
    search_fields = ["order_number", "email", "tracking_number", "stripe_payment_intent_id"]
    readonly_fields = [
        "order_number",
        "created_at",
        "updated_at",
        "_stripe_link",
        "_tracking_link",
        "_order_summary",
    ]
    ordering = ["-created_at"]
    date_hierarchy = "created_at"
    list_per_page = 30
    inlines = [ShippingAddressInline, OrderItemInline, OrderStatusEventInline]
    actions = ["action_enqueue_fulfillment"]

    fieldsets = [
        (_("Order Info"), {
            "fields": [
                ("order_number", "status"),
                ("user", "email"),
                "payment_method",
                "created_at",
                "updated_at",
            ],
        }),
        (_("Pricing"), {
            "fields": [
                ("subtotal", "shipping_cost"),
                ("discount_amount", "tax_amount"),
                "total",
                "_order_summary",
            ],
        }),
        (_("Payment"), {
            "fields": [
                "stripe_payment_intent_id",
                "stripe_checkout_session_id",
                "_stripe_link",
            ],
        }),
        (_("Fulfillment"), {
            "fields": [
                "fulfillment_provider",
                "printful_order_id",
                "printify_order_id",
            ],
        }),
        (_("Shipping & Tracking"), {
            "fields": [
                ("tracking_number", "carrier"),
                "tracking_url",
                "_tracking_link",
                ("shipped_at", "delivered_at"),
            ],
        }),
        (_("Notes"), {
            "fields": ["notes"],
            "classes": ["collapse"],
        }),
    ]

    # ------ Custom Display Methods ------

    @display(description=_("Status"), ordering="status")
    def _status_badge(self, obj: Order) -> str:
        bg, fg = _STATUS_COLORS.get(obj.status, ("#f3f4f6", "#374151"))
        return format_html(
            '<span style="background:{};color:{};border-radius:999px;'
            'padding:3px 12px;font-size:12px;font-weight:600;">{}</span>',
            bg, fg, obj.get_status_display(),
        )

    @display(description=_("Total"), ordering="total")
    def _total_display(self, obj: Order) -> str:
        return format_html(
            '<strong style="color:#059669;">${}</strong>',
            f"{obj.total:.2f}",
        )

    @display(description=_("Provider"))
    def _fulfillment_provider(self, obj: Order) -> str:
        if not obj.fulfillment_provider:
            return format_html('<span style="color:#9ca3af;">—</span>')
        colors = {"printful": "#4f46e5", "printify": "#0891b2"}
        color = colors.get(obj.fulfillment_provider, "#6b7280")
        return format_html(
            '<span style="color:{};font-weight:600;">{}</span>',
            color, obj.fulfillment_provider.capitalize(),
        )

    @display(description=_("Stripe Dashboard"))
    def _stripe_link(self, obj: Order) -> str:
        if not obj.stripe_payment_intent_id:
            return "—"
        url = f"https://dashboard.stripe.com/payments/{obj.stripe_payment_intent_id}"
        return format_html(
            '<a href="{}" target="_blank" rel="noopener" '
            'style="color:#4f46e5;text-decoration:underline;">View in Stripe ↗</a>',
            url,
        )

    @display(description=_("Tracking"))
    def _tracking_link(self, obj: Order) -> str:
        if not obj.tracking_url:
            return obj.tracking_number or "—"
        return format_html(
            '<a href="{}" target="_blank" rel="noopener" '
            'style="color:#4f46e5;text-decoration:underline;">{} ↗</a>',
            obj.tracking_url,
            obj.tracking_number or "Track Package",
        )

    @display(description=_("Summary"))
    def _order_summary(self, obj: Order) -> str:
        items = obj.items.all()
        if not items:
            return "—"
        rows = "".join(
            f"<tr><td>{item.product_name}</td>"
            f"<td style='text-align:center'>{item.quantity}</td>"
            f"<td style='text-align:right'>${item.line_total:.2f}</td></tr>"
            for item in items
        )
        return format_html(
            '<table style="width:100%;font-size:13px;border-collapse:collapse;">'
            "<thead><tr>"
            "<th style='text-align:left'>Product</th>"
            "<th style='text-align:center'>Qty</th>"
            "<th style='text-align:right'>Total</th>"
            "</tr></thead><tbody>{}</tbody></table>",
            format_html(rows),
        )

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.select_related("user", "shipping_address").prefetch_related("items")

    def get_urls(self):
        urls = super().get_urls()
        custom_urls = [
            path(
                "fulfillment-queue/",
                self.admin_site.admin_view(self.fulfillment_queue_view),
                name="orders_order_fulfillment_queue",
            ),
            path(
                "<int:order_id>/fulfillment-compose/",
                self.admin_site.admin_view(self.fulfillment_compose_view),
                name="orders_order_fulfillment_compose",
            ),
            path(
                "fulfillment-history/",
                self.admin_site.admin_view(self.fulfillment_history_view),
                name="orders_order_fulfillment_history",
            ),
            path(
                "export-excel/",
                self.admin_site.admin_view(self.export_excel_view),
                name="orders_order_export_excel",
            ),
        ]
        return custom_urls + urls

    @staticmethod
    def _parse_variant_tokens(variant_description: str) -> tuple[str, str]:
        color = ""
        size = ""
        for raw_part in (variant_description or "").split("/"):
            part = raw_part.strip()
            if ":" not in part:
                continue
            key, value = part.split(":", 1)
            k = key.strip().lower()
            v = value.strip()
            if k == "color":
                color = v
            elif k == "size":
                size = v
        return color, size

    @staticmethod
    def _resolve_asset_url_from_input(
        request: HttpRequest,
        field_prefix: str,
    ) -> str:
        raw_url = request.POST.get(f"{field_prefix}_url", "").strip()
        if raw_url:
            return raw_url

        upload = request.FILES.get(f"{field_prefix}_file")
        if not upload:
            return ""

        safe_name = get_valid_filename(upload.name or f"{field_prefix}.png")
        timestamp = timezone.now().strftime("%Y%m%d%H%M%S")
        storage_path = f"fulfillment_assets/{timestamp}_{safe_name}"
        saved_path = default_storage.save(storage_path, upload)
        return default_storage.url(saved_path)

    def export_excel_view(self, request: HttpRequest) -> HttpResponse:
        """
        Export current filtered Order changelist as an Excel file (.xlsx).
        Reuses the same filters/search currently applied in admin list.
        """
        if not self.has_view_permission(request):
            raise PermissionDenied

        changelist = self.get_changelist_instance(request)
        queryset = (
            changelist.get_queryset(request)
            .select_related("shipping_address", "user")
            .order_by("-created_at")
        )

        timestamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
        workbook = Workbook()
        sheet = workbook.active
        sheet.title = "Orders"
        sheet.append(
            [
                "Order Number",
                "Status",
                "Payment Method",
                "Email",
                "Subtotal",
                "Shipping Cost",
                "Discount",
                "Tax",
                "Total",
                "Currency",
                "Provider",
                "Tracking Number",
                "Country",
                "Created At (UTC)",
            ]
        )
        for order in queryset:
            shipping_country = order.shipping_address.country if hasattr(order, "shipping_address") else ""
            sheet.append(
                [
                    order.order_number,
                    order.get_status_display(),
                    order.get_payment_method_display(),
                    order.email,
                    f"{order.subtotal:.2f}",
                    f"{order.shipping_cost:.2f}",
                    f"{order.discount_amount:.2f}",
                    f"{order.tax_amount:.2f}",
                    f"{order.total:.2f}",
                    "USD",
                    order.fulfillment_provider,
                    order.tracking_number,
                    shipping_country,
                    order.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                ]
            )

        response = HttpResponse(
            content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        response["Content-Disposition"] = f'attachment; filename="orders_export_{timestamp}.xlsx"'
        workbook.save(response)
        return response

    def fulfillment_compose_view(self, request: HttpRequest, order_id: int) -> HttpResponse:
        """
        Compose payload in Flashship-like format, then queue send task.
        """
        if not self.has_change_permission(request):
            raise PermissionDenied

        order = (
            Order.objects.select_related("shipping_address", "user")
            .prefetch_related("items")
            .filter(pk=order_id)
            .first()
        )
        if order is None:
            self.message_user(request, "Order không tồn tại.", level=messages.ERROR)
            return redirect("admin:orders_order_fulfillment_queue")

        if order.status != Order.Status.PAID:
            self.message_user(
                request,
                f"Order {order.order_number} không ở trạng thái PAID.",
                level=messages.WARNING,
            )
            return redirect("admin:orders_order_fulfillment_queue")

        if not hasattr(order, "shipping_address"):
            self.message_user(
                request,
                f"Order {order.order_number} chưa có địa chỉ giao hàng.",
                level=messages.ERROR,
            )
            return redirect("admin:orders_order_fulfillment_queue")

        line_configs: list[dict] = []
        for item in order.items.all():
            color, size = self._parse_variant_tokens(item.variant_description)
            line_configs.append(
                {
                    "item": item,
                    "initial_product_type": "t-shirt",
                    "initial_product_name": item.product_name,
                    "initial_color": color,
                    "initial_size": size,
                    "initial_variant_id": item.printify_variant_id or item.printful_variant_id or item.sku,
                    "initial_quantity": item.quantity,
                }
            )

        if request.method == "POST":
            payload_items: list[dict] = []
            validation_errors: list[str] = []

            for config in line_configs:
                item = config["item"]
                prefix = f"item_{item.id}"
                product_type = request.POST.get(f"{prefix}_product_type", "").strip()
                product_name = request.POST.get(f"{prefix}_product_name", "").strip() or item.product_name
                color = request.POST.get(f"{prefix}_color", "").strip()
                size = request.POST.get(f"{prefix}_size", "").strip()
                variant_id = request.POST.get(f"{prefix}_variant_id", "").strip()
                quantity_raw = request.POST.get(f"{prefix}_quantity", "").strip()
                note = request.POST.get(f"{prefix}_note", "").strip()
                special_print_area = request.POST.get(f"{prefix}_special_print_area") == "on"

                if not quantity_raw.isdigit() or int(quantity_raw) <= 0:
                    validation_errors.append(f"{item.sku}: Quantity không hợp lệ.")
                    continue
                quantity = int(quantity_raw)

                design_front = self._resolve_asset_url_from_input(request, f"{prefix}_design_front")
                design_back = self._resolve_asset_url_from_input(request, f"{prefix}_design_back")
                mockup_front = self._resolve_asset_url_from_input(request, f"{prefix}_mockup_front")
                mockup_back = self._resolve_asset_url_from_input(request, f"{prefix}_mockup_back")

                required_missing = []
                if not product_type:
                    required_missing.append("product_type")
                if not color:
                    required_missing.append("color")
                if not size:
                    required_missing.append("size")
                if not variant_id:
                    required_missing.append("variant_id")
                if not design_front:
                    required_missing.append("design.front")
                if not mockup_front:
                    required_missing.append("mockup.front")
                if required_missing:
                    validation_errors.append(
                        f"{item.sku}: thiếu trường bắt buộc ({', '.join(required_missing)})."
                    )
                    continue

                payload_items.append(
                    {
                        "order_item_id": item.id,
                        "sku": item.sku,
                        "product_type": product_type,
                        "product": product_name,
                        "color": color,
                        "size": size,
                        "variant_id": variant_id,
                        "quantity": quantity,
                        "product_note": note,
                        "special_print_area": special_print_area,
                        "design": {
                            "front": design_front,
                            "back": design_back,
                        },
                        "mockup": {
                            "front": mockup_front,
                            "back": mockup_back,
                        },
                    }
                )

            if validation_errors:
                for message in validation_errors[:5]:
                    self.message_user(request, message, level=messages.ERROR)
                return redirect(request.path)

            shipping = order.shipping_address
            payload = {
                "provider": "flashship",
                "order_number": order.order_number,
                "submitted_at": timezone.now().isoformat(),
                "customer": {
                    "email": order.email,
                    "full_name": shipping.full_name,
                    "phone": shipping.phone,
                },
                "shipping_address": {
                    "address_line1": shipping.address_line1,
                    "address_line2": shipping.address_line2,
                    "city": shipping.city,
                    "state": shipping.state,
                    "postal_code": shipping.postal_code,
                    "country": shipping.country,
                },
                "items": payload_items,
            }

            submission = FulfillmentSubmission.objects.create(
                order=order,
                provider="flashship",
                status=FulfillmentSubmission.Status.QUEUED,
                payload=payload,
                queued_at=timezone.now(),
                created_by=request.user if request.user.is_authenticated else None,
            )
            submit_flashship_submission_task.apply_async(
                kwargs={"submission_id": submission.pk},
                queue="fulfillment",
                countdown=1,
            )
            self.message_user(
                request,
                (
                    f"Queued Flashship submission for {order.order_number}. "
                    f"Submission ID: {submission.pk}"
                ),
                level=messages.SUCCESS,
            )
            return redirect("admin:orders_order_fulfillment_history")

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": f"Flashship Fulfillment Composer - {order.order_number}",
            "order": order,
            "line_configs": line_configs,
            "product_type_choices": [
                ("t-shirt", "T-Shirt"),
                ("hoodie", "Hoodie"),
                ("sweatshirt", "Sweatshirt"),
                ("mug", "Mug"),
                ("poster", "Poster"),
                ("other", "Other"),
            ],
        }
        return TemplateResponse(
            request,
            "admin/orders/order/fulfillment_compose.html",
            context,
        )

    def _fulfillment_base_queryset(self):
        return (
            Order.objects.filter(status=Order.Status.PAID)
            .select_related("shipping_address", "user")
            .prefetch_related("items")
            .order_by("created_at")
        )

    def _fulfillment_history_base_queryset(self):
        return (
            Order.objects.filter(
                Q(fulfillment_provider__isnull=False) & ~Q(fulfillment_provider="")
                | Q(printful_order_id__isnull=False) & ~Q(printful_order_id="")
                | Q(printify_order_id__isnull=False) & ~Q(printify_order_id="")
                | Q(status__in=[Order.Status.FULFILLING, Order.Status.SHIPPED, Order.Status.DELIVERED])
            )
            .select_related("shipping_address", "user")
            .prefetch_related("items", "fulfillment_submissions")
            .order_by("-updated_at")
            .distinct()
        )

    def fulfillment_queue_view(self, request: HttpRequest) -> HttpResponse:
        """
        Admin screen for paid orders waiting to be pushed to POD fulfillment.

        - Lists only PAID orders (ready for fulfillment)
        - Supports quick search by order number / email / recipient / SKU
        - Allows queueing selected orders to Celery fulfillment queue
        - Optional provider override per submit (printful/printify)
        """
        if not self.has_view_permission(request):
            raise PermissionDenied

        query = request.GET.get("q", "").strip()
        page_number = request.GET.get("page", "1")
        selected_provider = request.GET.get("provider", "").strip().lower()
        provider_choices = list(FulfillmentSetting.Provider.choices)
        valid_provider_values = {value for value, _label in provider_choices}

        if request.method == "POST":
            single_order_id = request.POST.get("queue_single_order_id", "").strip()
            selected_ids = [int(raw_id) for raw_id in request.POST.getlist("order_ids") if raw_id.isdigit()]
            if single_order_id.isdigit():
                order_ids = [int(single_order_id)]
            else:
                order_ids = selected_ids
            selected_provider = request.POST.get("provider", "").strip().lower()
            redirect_query = request.POST.get("redirect_query", "").strip()

            if selected_provider and selected_provider not in valid_provider_values:
                self.message_user(request, "Provider không hợp lệ.", level=messages.ERROR)
                return redirect(
                    f"{request.path}?{redirect_query}" if redirect_query else request.path
                )

            if not order_ids:
                self.message_user(request, "Vui lòng chọn ít nhất 1 đơn.", level=messages.WARNING)
                return redirect(
                    f"{request.path}?{redirect_query}" if redirect_query else request.path
                )

            queued = 0
            target_orders = self._fulfillment_base_queryset().filter(pk__in=order_ids)
            for order in target_orders:
                kwargs: dict[str, object] = {"order_id": order.pk}
                if selected_provider:
                    kwargs["provider_name"] = selected_provider
                fulfill_order_task.apply_async(
                    kwargs=kwargs,
                    queue="fulfillment",
                    countdown=1,
                )
                queued += 1

            skipped = max(len(order_ids) - queued, 0)
            provider_label = selected_provider or "active setting"
            self.message_user(
                request,
                (
                    f"Queued {queued} order(s) to fulfillment queue "
                    f"(provider: {provider_label}). Skipped {skipped} order(s)."
                ),
                level=messages.SUCCESS,
            )
            return redirect(
                f"{request.path}?{redirect_query}" if redirect_query else request.path
            )

        queryset = self._fulfillment_base_queryset()
        if query:
            queryset = queryset.filter(
                Q(order_number__icontains=query)
                | Q(email__icontains=query)
                | Q(shipping_address__full_name__icontains=query)
                | Q(items__sku__icontains=query)
            ).distinct()
        if selected_provider in valid_provider_values:
            queryset = queryset.filter(
                Q(fulfillment_provider__iexact=selected_provider) | Q(fulfillment_provider="")
            )

        paginator = Paginator(queryset, 25)
        page_obj = paginator.get_page(page_number)
        active_setting = FulfillmentSetting.objects.filter(is_active=True).order_by("-updated_at").first()
        query_string = urlencode(
            {
                "q": query,
                "provider": selected_provider,
                "page": page_obj.number,
            }
        )

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Fulfillment Queue",
            "subtitle": "Paid orders ready to send to production",
            "page_obj": page_obj,
            "query": query,
            "selected_provider": selected_provider,
            "provider_choices": provider_choices,
            "active_setting": active_setting,
            "query_string": query_string,
            "total_paid_count": queryset.count(),
        }
        return TemplateResponse(
            request,
            "admin/orders/order/fulfillment_queue.html",
            context,
        )

    def fulfillment_history_view(self, request: HttpRequest) -> HttpResponse:
        """Admin screen to track orders already sent to fulfillment providers."""
        if not self.has_view_permission(request):
            raise PermissionDenied

        query = request.GET.get("q", "").strip()
        provider = request.GET.get("provider", "").strip().lower()
        status = request.GET.get("status", "").strip().lower()
        page_number = request.GET.get("page", "1")
        provider_choices = list(FulfillmentSetting.Provider.choices)
        valid_provider_values = {value for value, _label in provider_choices}
        valid_status_values = {value for value, _label in Order.Status.choices}

        queryset = self._fulfillment_history_base_queryset()
        if query:
            queryset = queryset.filter(
                Q(order_number__icontains=query)
                | Q(email__icontains=query)
                | Q(shipping_address__full_name__icontains=query)
                | Q(items__sku__icontains=query)
                | Q(printful_order_id__icontains=query)
                | Q(printify_order_id__icontains=query)
            ).distinct()
        if provider in valid_provider_values:
            queryset = queryset.filter(fulfillment_provider__iexact=provider)
        if status in valid_status_values:
            queryset = queryset.filter(status=status)

        paginator = Paginator(queryset, 25)
        page_obj = paginator.get_page(page_number)

        context = {
            **self.admin_site.each_context(request),
            "opts": self.model._meta,
            "title": "Fulfillment History",
            "subtitle": "Orders already submitted to production",
            "page_obj": page_obj,
            "query": query,
            "selected_provider": provider,
            "selected_status": status,
            "provider_choices": provider_choices,
            "status_choices": Order.Status.choices,
            "total_count": queryset.count(),
        }
        return TemplateResponse(
            request,
            "admin/orders/order/fulfillment_history.html",
            context,
        )

    @admin.action(description="Queue fulfillment for selected paid orders")
    def action_enqueue_fulfillment(self, request: HttpRequest, queryset):
        queued = 0
        skipped = 0
        for order in queryset:
            if order.status != Order.Status.PAID:
                skipped += 1
                continue
            fulfill_order_task.apply_async(
                kwargs={"order_id": order.pk},
                queue="fulfillment",
                countdown=1,
            )
            queued += 1
        self.message_user(
            request,
            f"Queued {queued} order(s) for fulfillment. Skipped {skipped} order(s).",
        )


@admin.register(StripeWebhookEvent)
class StripeWebhookEventAdmin(ModelAdmin):
    list_display = ["event_id", "event_type", "order", "processed", "received_at"]
    list_filter = ["event_type", "processed", "received_at"]
    search_fields = ["event_id", "order__order_number"]
    ordering = ["-received_at"]


@admin.register(FulfillmentSetting)
class FulfillmentSettingAdmin(ModelAdmin):
    list_display = ["name", "provider", "is_active", "auto_submit_on_paid", "updated_at"]
    list_filter = ["provider", "is_active", "auto_submit_on_paid"]
    search_fields = ["name", "provider", "notes"]
    list_editable = ["is_active", "auto_submit_on_paid"]
    ordering = ["-updated_at"]


@admin.register(FulfillmentSubmission)
class FulfillmentSubmissionAdmin(ModelAdmin):
    list_display = [
        "id",
        "order",
        "provider",
        "status",
        "external_submission_id",
        "queued_at",
        "sent_at",
        "created_at",
    ]
    list_filter = ["provider", "status", "created_at", "queued_at", "sent_at"]
    search_fields = [
        "order__order_number",
        "order__email",
        "external_submission_id",
        "error_message",
    ]
    readonly_fields = [
        "order",
        "provider",
        "status",
        "payload",
        "response_payload",
        "external_submission_id",
        "error_message",
        "queued_at",
        "sent_at",
        "created_by",
        "created_at",
        "updated_at",
    ]
    ordering = ["-created_at"]

    def has_add_permission(self, request):
        return False
