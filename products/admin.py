"""
products/admin.py

Django admin configuration for Products using django-unfold theme.
Features:
  - ProductVariant as TabularInline with color swatches
  - ProductImage as StackedInline
  - Attribute value management
  - Slug auto-generation
  - Rich list displays with stock indicators
"""

from django.contrib import admin
from django.utils.html import format_html
from django.utils.translation import gettext_lazy as _
from unfold.admin import ModelAdmin, TabularInline, StackedInline
from unfold.decorators import display

from .models import (
    Category,
    Product,
    ProductAttribute,
    ProductAttributeValue,
    ProductImage,
    ProductReview,
    ProductVariant,
    WishlistItem,
)


# ============================================================
# Inlines
# ============================================================

class ProductImageInline(StackedInline):
    model = ProductImage
    extra = 1
    max_num = 10
    fields = ["image", "alt_text", "is_primary", "sort_order"]
    readonly_fields = ["_preview"]

    @display(description=_("Preview"))
    def _preview(self, obj: ProductImage) -> str:
        if obj.image:
            return format_html(
                '<img src="{}" style="height:80px;border-radius:8px;object-fit:cover;" />',
                obj.image.url,
            )
        return "—"


class ProductVariantInline(TabularInline):
    model = ProductVariant
    extra = 1
    fields = [
        "sku",
        "attribute_values_display",
        "price",
        "compare_price",
        "stock",
        "printful_variant_id",
        "variant_image",
        "is_active",
    ]
    readonly_fields = ["attribute_values_display"]
    filter_horizontal = []

    # Override to show M2M inline properly
    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.prefetch_related("attribute_values__attribute")

    @display(description=_("Attributes"))
    def attribute_values_display(self, obj: ProductVariant) -> str:
        if not obj.pk:
            return "—"
        values = obj.attribute_values.all()
        if not values:
            return "—"
        tags = " ".join(
            f'<span style="background:#f3f4f6;border-radius:4px;padding:2px 8px;'
            f'font-size:12px;">{v.attribute.name}: {v.name}</span>'
            for v in values
        )
        return format_html(tags)


class ProductAttributeValueInline(TabularInline):
    model = ProductAttributeValue
    extra = 2
    fields = ["name", "slug", "color_hex", "swatch_image", "sort_order"]
    readonly_fields = ["_color_preview"]

    @display(description=_("Preview"))
    def _color_preview(self, obj: ProductAttributeValue) -> str:
        if obj.color_hex:
            return format_html(
                '<div style="width:24px;height:24px;border-radius:50%;'
                'background:{};border:1px solid #ccc;"></div>',
                obj.color_hex,
            )
        return "—"


# ============================================================
# Category Admin
# ============================================================

@admin.register(Category)
class CategoryAdmin(ModelAdmin):
    list_display = ["name", "_parent", "is_active", "sort_order", "_product_count"]
    list_filter = ["is_active", "parent"]
    search_fields = ["name", "slug"]
    prepopulated_fields = {"slug": ("name",)}
    ordering = ["sort_order", "name"]
    list_editable = ["sort_order", "is_active"]
    list_per_page = 30

    fieldsets = [
        (None, {"fields": ["name", "slug", "description", "image"]}),
        (_("Hierarchy"), {"fields": ["parent"]}),
        (_("Settings"), {"fields": ["is_active", "sort_order"]}),
    ]

    @display(description=_("Parent"))
    def _parent(self, obj: Category) -> str:
        return obj.parent.name if obj.parent else "—"

    @display(description=_("Products"))
    def _product_count(self, obj: Category) -> str:
        count = obj.products.filter(is_active=True).count()
        return format_html(
            '<span style="background:#dbeafe;color:#1d4ed8;border-radius:999px;'
            'padding:2px 10px;font-size:12px;font-weight:600;">{}</span>',
            count,
        )


# ============================================================
# Product Admin
# ============================================================

@admin.register(Product)
class ProductAdmin(ModelAdmin):
    list_display = [
        "name",
        "category",
        "_price_range",
        "_stock_status",
        "is_active",
        "is_featured",
        "created_at",
    ]
    list_filter = ["is_active", "is_featured", "category"]
    search_fields = ["name", "slug", "variants__sku"]
    prepopulated_fields = {"slug": ("name",)}
    ordering = ["-created_at"]
    list_editable = ["is_active", "is_featured"]
    list_per_page = 25
    date_hierarchy = "created_at"
    inlines = [ProductImageInline, ProductVariantInline]

    fieldsets = [
        (None, {
            "fields": ["category", "name", "slug", "short_description", "description"],
        }),
        (_("POD Integration"), {
            "fields": ["printful_product_id", "printify_product_id"],
            "classes": ["collapse"],
        }),
        (_("SEO"), {
            "fields": ["meta_title", "meta_description"],
            "classes": ["collapse"],
        }),
        (_("Settings"), {
            "fields": ["is_active", "is_featured", "sort_order"],
        }),
    ]

    @display(description=_("Price Range"))
    def _price_range(self, obj: Product) -> str:
        return format_html(
            '<span style="font-weight:600;color:#059669;">{}</span>',
            obj.price_range_display,
        )

    @display(description=_("Stock"))
    def _stock_status(self, obj: Product) -> str:
        if obj.is_in_stock:
            return format_html(
                '<span style="background:#d1fae5;color:#065f46;border-radius:999px;'
                'padding:2px 10px;font-size:12px;font-weight:600;">In Stock</span>'
            )
        return format_html(
            '<span style="background:#fee2e2;color:#991b1b;border-radius:999px;'
            'padding:2px 10px;font-size:12px;font-weight:600;">Out of Stock</span>'
        )

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs.prefetch_related("variants", "images")


# ============================================================
# ProductAttribute Admin
# ============================================================

@admin.register(ProductAttribute)
class ProductAttributeAdmin(ModelAdmin):
    list_display = ["name", "slug", "display_type", "sort_order", "_values_count"]
    list_filter = ["display_type"]
    search_fields = ["name"]
    prepopulated_fields = {"slug": ("name",)}
    list_editable = ["sort_order"]
    inlines = [ProductAttributeValueInline]

    @display(description=_("Values"))
    def _values_count(self, obj: ProductAttribute) -> int:
        return obj.values.count()


@admin.register(ProductReview)
class ProductReviewAdmin(ModelAdmin):
    list_display = [
        "product",
        "reviewer_name",
        "rating",
        "is_approved",
        "created_at",
    ]
    list_filter = ["is_approved", "rating", "created_at"]
    search_fields = ["product__name", "reviewer_name", "reviewer_email", "comment"]
    list_editable = ["is_approved"]
    ordering = ["-created_at"]


@admin.register(WishlistItem)
class WishlistItemAdmin(ModelAdmin):
    list_display = ["user", "product", "created_at"]
    list_filter = ["created_at"]
    search_fields = ["user__username", "user__email", "product__name", "product__slug"]
    ordering = ["-created_at"]
