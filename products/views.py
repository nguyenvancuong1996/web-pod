"""
Product views and HTMX endpoints for Phase 4.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from typing import Any

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Avg, Count, Max, Min, Q, Sum
from django.http import HttpRequest, HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_GET, require_POST

from .models import (
    Category,
    Product,
    ProductAttributeValue,
    ProductReview,
    ProductVariant,
    WishlistItem,
)


@dataclass(frozen=True)
class AttributeOption:
    """Represents one selectable value for an attribute."""

    attribute_slug: str
    attribute_name: str
    value_slug: str
    value_name: str
    color_hex: str
    sort_order: int


def _get_sold_count_map(product_ids: list[int]) -> dict[int, int]:
    """
    Aggregate sold quantity by product from OrderItem.
    If orders app is unavailable/migrating, gracefully fallback to zeros.
    """

    if not product_ids:
        return {}
    try:
        from orders.models import Order, OrderItem
    except Exception:
        return {}

    paid_like_statuses = [
        Order.Status.PAID,
        Order.Status.FULFILLING,
        Order.Status.SHIPPED,
        Order.Status.DELIVERED,
    ]
    rows = (
        OrderItem.objects.filter(
            variant__product_id__in=product_ids,
            order__status__in=paid_like_statuses,
        )
        .values("variant__product_id")
        .annotate(total_qty=Sum("quantity"))
    )
    return {row["variant__product_id"]: int(row["total_qty"] or 0) for row in rows}


def _build_catalog_items(products: list[Product]) -> list[dict[str, Any]]:
    """
    Convert Product queryset list to UI-ready cards with stock/sold/discount/swatches.
    """

    sold_map = _get_sold_count_map([product.id for product in products])
    items: list[dict[str, Any]] = []

    for product in products:
        active_variants = [variant for variant in product.variants.all() if variant.is_active]
        if not active_variants:
            continue

        prices = [variant.price for variant in active_variants]
        min_price = min(prices)
        max_price = max(prices)
        top_discount = max(
            (variant.discount_percentage or 0 for variant in active_variants),
            default=0,
        )
        has_unlimited = any(variant.stock == -1 for variant in active_variants)
        stock_total = None if has_unlimited else sum(max(variant.stock, 0) for variant in active_variants)

        swatches: list[str] = []
        for variant in active_variants:
            for value in variant.attribute_values.all():
                if (
                    value.attribute.display_type == "color"
                    and value.color_hex
                    and value.color_hex not in swatches
                ):
                    swatches.append(value.color_hex)
            if len(swatches) >= 4:
                break

        default_variant = active_variants[0]
        items.append(
            {
                "product": product,
                "default_variant": default_variant,
                "min_price": min_price,
                "max_price": max_price,
                "top_discount": top_discount,
                "stock_total": stock_total,
                "sold_count": sold_map.get(product.id, 0),
                "swatches": swatches[:4],
            }
        )
    return items


def _resolve_root_category(category: Category) -> Category:
    """Return top-level parent category."""

    current = category
    while current.parent_id:
        current = current.parent  # type: ignore[assignment]
    return current


def _build_catalog_sections(catalog_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group catalog items by root category for homepage display."""

    grouped: dict[int, dict[str, Any]] = {}
    for item in catalog_items:
        root = _resolve_root_category(item["product"].category)
        bucket = grouped.setdefault(
            root.id,
            {
                "slug": root.slug,
                "name": root.name,
                "description": root.description,
                "items": [],
            },
        )
        bucket["items"].append(item)

    return sorted(grouped.values(), key=lambda section: section["name"])


def _parse_decimal(raw_value: str | None) -> Decimal | None:
    """Parse decimal safely from query params."""

    if not raw_value:
        return None
    text = raw_value.strip()
    if not text:
        return None
    try:
        value = Decimal(text)
    except InvalidOperation:
        return None
    return value if value >= 0 else None


def _wishlist_product_ids(user, product_ids: list[int]) -> set[int]:
    if not getattr(user, "is_authenticated", False) or not product_ids:
        return set()
    return set(
        WishlistItem.objects.filter(user=user, product_id__in=product_ids).values_list(
            "product_id",
            flat=True,
        )
    )


def _review_summary(product: Product) -> dict[str, Any]:
    """Aggregate approved review count and average rating."""

    metrics = product.reviews.filter(is_approved=True).aggregate(
        avg_rating=Avg("rating"),
        review_count=Count("id"),
    )
    avg_rating = metrics["avg_rating"] or 0
    review_count = int(metrics["review_count"] or 0)
    return {
        "avg_rating": round(float(avg_rating), 1) if review_count else 0,
        "review_count": review_count,
    }


def _extract_selected_options(request: HttpRequest) -> dict[str, str]:
    """
    Parse selected attributes from query params.
    Expected format: attr_<attribute_slug>=<value_slug>
    """

    selected: dict[str, str] = {}
    for key, value in request.GET.items():
        if not key.startswith("attr_"):
            continue
        if not value:
            continue
        selected[key.removeprefix("attr_")] = value
    return selected


def _build_attribute_groups(
    product: Product,
    selected: dict[str, str],
) -> list[dict[str, Any]]:
    """Build UI-ready attribute groups from active variants."""

    groups: dict[str, dict[str, Any]] = {}
    variants = (
        product.variants.filter(is_active=True)
        .prefetch_related("attribute_values__attribute")
        .all()
    )

    for variant in variants:
        for value in variant.attribute_values.all():
            attr = value.attribute
            group = groups.setdefault(
                attr.slug,
                {
                    "slug": attr.slug,
                    "name": attr.name,
                    "display_type": attr.display_type,
                    "sort_order": attr.sort_order,
                    "selected_value": selected.get(attr.slug, ""),
                    "values": {},
                },
            )
            group["values"][value.slug] = AttributeOption(
                attribute_slug=attr.slug,
                attribute_name=attr.name,
                value_slug=value.slug,
                value_name=value.name,
                color_hex=value.color_hex,
                sort_order=value.sort_order,
            )

    ordered_groups = sorted(groups.values(), key=lambda item: item["sort_order"])
    for group in ordered_groups:
        group["values"] = sorted(
            group["values"].values(),
            key=lambda item: item.sort_order,
        )
    return ordered_groups


def _variant_attr_map(variant: ProductVariant) -> dict[str, str]:
    """Map each attribute slug to selected value slug for a variant."""

    return {
        value.attribute.slug: value.slug
        for value in variant.attribute_values.all()
    }


def _resolve_variant(product: Product, selected: dict[str, str]) -> ProductVariant | None:
    """
    Resolve best matching variant for selected options.
    - If no selection: return first active variant.
    - If partial selection: return first active variant matching provided attrs.
    """

    variants = (
        product.variants.filter(is_active=True)
        .prefetch_related("attribute_values__attribute")
        .all()
    )
    if not variants:
        return None
    if not selected:
        return variants[0]

    for variant in variants:
        attr_map = _variant_attr_map(variant)
        if all(attr_map.get(key) == value for key, value in selected.items()):
            return variant
    return None


@require_GET
def product_catalog(request: HttpRequest) -> HttpResponse:
    """Catalog page with richer product cards."""

    selected_group = request.GET.get("group", "").strip()
    selected_category = request.GET.get("category", "").strip()
    search_query = request.GET.get("q", "").strip()
    selected_min_price = _parse_decimal(request.GET.get("min_price"))
    selected_max_price = _parse_decimal(request.GET.get("max_price"))
    selected_colors = sorted(
        {
            value.strip()
            for value in request.GET.getlist("colors")
            if value and value.strip()
        }
    )

    base_qs = Product.objects.filter(is_active=True)
    if selected_category:
        base_qs = base_qs.filter(category__slug=selected_category)
    elif selected_group:
        base_qs = base_qs.filter(
            Q(category__slug=selected_group) | Q(category__parent__slug=selected_group)
        )
    if search_query:
        base_qs = base_qs.filter(name__icontains=search_query)

    price_bounds = ProductVariant.objects.filter(
        is_active=True,
        product__in=base_qs,
    ).aggregate(min_price=Min("price"), max_price=Max("price"))

    color_qs = (
        ProductAttributeValue.objects.filter(
            attribute__slug="color",
            variants__is_active=True,
            variants__product__in=base_qs,
        )
        .distinct()
        .order_by("sort_order", "name")
    )
    color_options = [
        {
            "slug": color.slug,
            "name": color.name,
            "hex": color.color_hex or "#CBD5E1",
            "selected": color.slug in selected_colors,
        }
        for color in color_qs
    ]

    product_qs = base_qs
    if selected_min_price is not None:
        product_qs = product_qs.filter(
            variants__is_active=True,
            variants__price__gte=selected_min_price,
        )
    if selected_max_price is not None:
        product_qs = product_qs.filter(
            variants__is_active=True,
            variants__price__lte=selected_max_price,
        )
    if selected_colors:
        product_qs = product_qs.filter(
            variants__is_active=True,
            variants__attribute_values__attribute__slug="color",
            variants__attribute_values__slug__in=selected_colors,
        )
    product_qs = product_qs.distinct()

    products = list(
        product_qs
        .prefetch_related(
            "images",
            "variants__attribute_values__attribute",
        )
        .select_related("category", "category__parent")
    )
    catalog_items = _build_catalog_items(products)
    sections = _build_catalog_sections(catalog_items)
    wished_ids = _wishlist_product_ids(
        request.user,
        [item["product"].id for item in catalog_items],
    )
    for item in catalog_items:
        item["is_wishlisted"] = item["product"].id in wished_ids
    context = {
        "catalog_items": catalog_items,
        "catalog_sections": sections,
        "product_count": len(catalog_items),
        "selected_group": selected_group,
        "selected_category": selected_category,
        "search_query": search_query,
        "selected_min_price": selected_min_price,
        "selected_max_price": selected_max_price,
        "selected_colors": selected_colors,
        "color_options": color_options,
        "available_min_price": price_bounds["min_price"],
        "available_max_price": price_bounds["max_price"],
    }
    if getattr(request, "htmx", False):
        return render(request, "products/partials/catalog_sections.html", context)
    return render(request, "products/catalog.html", context)


@require_GET
def product_detail(request: HttpRequest, slug: str) -> HttpResponse:
    """Render product detail page."""

    product = get_object_or_404(
        Product.objects.prefetch_related("images", "variants__attribute_values__attribute"),
        slug=slug,
        is_active=True,
    )
    selected = _extract_selected_options(request)
    selected_variant = _resolve_variant(product, selected)
    if selected_variant and not selected:
        selected = _variant_attr_map(selected_variant)
    attribute_groups = _build_attribute_groups(product, selected)
    sold_count = _get_sold_count_map([product.id]).get(product.id, 0)
    review_summary = _review_summary(product)
    reviews = product.reviews.filter(is_approved=True).select_related("user")[:10]
    is_wishlisted = (
        request.user.is_authenticated
        and WishlistItem.objects.filter(user=request.user, product=product).exists()
    )

    context = {
        "product": product,
        "selected_variant": selected_variant,
        "attribute_groups": attribute_groups,
        "sold_count": sold_count,
        "reviews": reviews,
        "review_summary": review_summary,
        "is_wishlisted": bool(is_wishlisted),
    }
    return render(request, "products/detail.html", context)


@require_GET
def hx_get_variant_price(request: HttpRequest, slug: str) -> HttpResponse:
    """
    HTMX endpoint that returns updated price/image/add-to-cart block.
    URL name: products:hx-get-variant-price
    """

    product = get_object_or_404(
        Product.objects.prefetch_related("images", "variants__attribute_values__attribute"),
        slug=slug,
        is_active=True,
    )
    selected = _extract_selected_options(request)
    selected_variant = _resolve_variant(product, selected)
    context = {
        "product": product,
        "selected_variant": selected_variant,
    }
    return render(request, "products/partials/variant_panel.html", context)


@require_GET
def category_detail(request: HttpRequest, slug: str) -> HttpResponse:
    """Simple category page to satisfy product model reverse URL."""

    from .models import Category

    category = get_object_or_404(Category, slug=slug, is_active=True)
    products = list(
        category.products.filter(is_active=True)
        .prefetch_related("images", "variants__attribute_values__attribute")
        .select_related("category")
    )
    catalog_items = _build_catalog_items(products)
    return render(
        request,
        "products/category.html",
        {
            "category": category,
            "catalog_items": catalog_items,
            "product_count": len(catalog_items),
        },
    )


@require_POST
def submit_review(request: HttpRequest, slug: str) -> HttpResponse:
    """Submit a product review from authenticated or guest user."""

    product = get_object_or_404(Product, slug=slug, is_active=True)
    rating_raw = request.POST.get("rating", "").strip()
    comment = request.POST.get("comment", "").strip()
    title = request.POST.get("title", "").strip()
    reviewer_name = request.POST.get("reviewer_name", "").strip()
    reviewer_email = request.POST.get("reviewer_email", "").strip()

    if not request.user.is_authenticated:
        if not reviewer_name:
            reviewer_name = "Khách hàng"
    else:
        reviewer_name = reviewer_name or request.user.get_full_name() or request.user.username
        reviewer_email = reviewer_email or request.user.email

    if not rating_raw.isdigit():
        return redirect(f"{product.get_absolute_url()}#reviews")
    rating = int(rating_raw)
    if rating < 1 or rating > 5 or not comment:
        return redirect(f"{product.get_absolute_url()}#reviews")

    ProductReview.objects.create(
        product=product,
        user=request.user if request.user.is_authenticated else None,
        reviewer_name=reviewer_name[:120],
        reviewer_email=reviewer_email,
        rating=rating,
        title=title[:180],
        comment=comment,
        is_approved=True,
    )
    return redirect(f"{product.get_absolute_url()}#reviews")


@login_required(login_url="customer_auth:login")
@require_POST
def toggle_wishlist(request: HttpRequest, slug: str) -> HttpResponse:
    """Add/remove product from current user's wishlist."""

    product = get_object_or_404(Product, slug=slug, is_active=True)
    item, created = WishlistItem.objects.get_or_create(
        user=request.user,
        product=product,
    )
    if created:
        messages.success(request, "Đã thêm sản phẩm vào wishlist.")
    else:
        item.delete()
        messages.info(request, "Đã xóa sản phẩm khỏi wishlist.")

    redirect_to = request.POST.get("next", "").strip()
    if redirect_to:
        return redirect(redirect_to)
    return redirect(product.get_absolute_url())


@login_required(login_url="customer_auth:login")
@require_GET
def wishlist_page(request: HttpRequest) -> HttpResponse:
    """Render wishlist for current authenticated user."""

    items = (
        WishlistItem.objects.filter(user=request.user)
        .select_related("product", "product__category")
        .prefetch_related("product__images", "product__variants")
        .order_by("-created_at")
    )
    return render(request, "products/wishlist.html", {"wishlist_items": items})
