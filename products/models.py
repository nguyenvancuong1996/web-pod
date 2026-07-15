"""
products/models.py

Core e-commerce product models following "Fat Models - Thin Views" principle.
Architecture:
  - Category        → Hierarchical product categories
  - Product         → Master product with base info
  - ProductAttribute → Attribute types (e.g., Size, Color)
  - ProductAttributeValue → Attribute values (e.g., L, XL, Red)
  - ProductVariant  → SKU-level variant: price + stock per attribute combination
  - ProductImage    → Multiple images per product
"""

from __future__ import annotations

from decimal import Decimal
from typing import Optional

from django.contrib.auth import get_user_model
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils.text import slugify
from django.utils.translation import gettext_lazy as _

User = get_user_model()


# ============================================================
# Category
# ============================================================

class Category(models.Model):
    """
    Hierarchical product category with self-referential parent.
    Supports unlimited nesting: Clothing → T-Shirts → Unisex Tees
    """

    name: str = models.CharField(_("Name"), max_length=255, unique=True)
    slug: str = models.SlugField(_("Slug"), max_length=255, unique=True, blank=True)
    description: str = models.TextField(_("Description"), blank=True)
    image: models.ImageField = models.ImageField(
        _("Image"),
        upload_to="categories/",
        blank=True,
        null=True,
    )
    parent: Optional[Category] = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="children",
        verbose_name=_("Parent Category"),
    )
    is_active: bool = models.BooleanField(_("Active"), default=True)
    sort_order: int = models.PositiveIntegerField(_("Sort Order"), default=0)
    created_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)
    updated_at: models.DateTimeField = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Category")
        verbose_name_plural = _("Categories")
        ordering = ["sort_order", "name"]
        indexes = [
            models.Index(fields=["slug"]),
            models.Index(fields=["is_active", "sort_order"]),
        ]

    def __str__(self) -> str:
        if self.parent:
            return f"{self.parent.name} → {self.name}"
        return self.name

    def save(self, *args, **kwargs) -> None:
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        from django.urls import reverse
        return reverse("products:category", kwargs={"slug": self.slug})

    @property
    def full_path(self) -> str:
        """Return full breadcrumb path: Clothing > T-Shirts > Unisex Tees"""
        parts = [self.name]
        parent = self.parent
        while parent:
            parts.insert(0, parent.name)
            parent = parent.parent
        return " > ".join(parts)


# ============================================================
# Product
# ============================================================

class Product(models.Model):
    """
    Master product record. Prices and stock live on ProductVariant.
    A product with no variants uses a single default variant.
    """

    category: Category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name="products",
        verbose_name=_("Category"),
    )
    name: str = models.CharField(_("Name"), max_length=500)
    slug: str = models.SlugField(_("Slug"), max_length=500, unique=True, blank=True)
    description: str = models.TextField(_("Description"), blank=True)
    short_description: str = models.CharField(
        _("Short Description"), max_length=500, blank=True
    )

    # Printful / Printify product IDs for POD sync
    printful_product_id: str = models.CharField(
        _("Printful Product ID"), max_length=255, blank=True, db_index=True
    )
    printify_product_id: str = models.CharField(
        _("Printify Product ID"), max_length=255, blank=True, db_index=True
    )

    # Display settings
    is_active: bool = models.BooleanField(_("Active"), default=True, db_index=True)
    is_featured: bool = models.BooleanField(_("Featured"), default=False)
    sort_order: int = models.PositiveIntegerField(_("Sort Order"), default=0)

    # SEO
    meta_title: str = models.CharField(_("Meta Title"), max_length=255, blank=True)
    meta_description: str = models.CharField(
        _("Meta Description"), max_length=500, blank=True
    )

    created_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)
    updated_at: models.DateTimeField = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Product")
        verbose_name_plural = _("Products")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["slug"]),
            models.Index(fields=["is_active", "is_featured"]),
            models.Index(fields=["category", "is_active"]),
        ]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs) -> None:
        if not self.slug:
            self.slug = slugify(self.name)
        if not self.meta_title:
            self.meta_title = self.name[:255]
        super().save(*args, **kwargs)

    def get_absolute_url(self) -> str:
        from django.urls import reverse
        return reverse("products:detail", kwargs={"slug": self.slug})

    # ------ Business Logic (Fat Model) ------

    @property
    def primary_image(self) -> Optional["ProductImage"]:
        """Return the primary image, fallback to first image."""
        return (
            self.images.filter(is_primary=True).first()
            or self.images.first()
        )

    @property
    def min_price(self) -> Optional[Decimal]:
        """Lowest price across all active variants (for display in listing)."""
        result = self.variants.filter(is_active=True).aggregate(
            min_price=models.Min("price")
        )
        return result["min_price"]

    @property
    def max_price(self) -> Optional[Decimal]:
        """Highest price across all active variants."""
        result = self.variants.filter(is_active=True).aggregate(
            max_price=models.Max("price")
        )
        return result["max_price"]

    @property
    def price_range_display(self) -> str:
        """Human-readable price range: '$19.99' or '$19.99 – $34.99'"""
        lo, hi = self.min_price, self.max_price
        if lo is None:
            return "N/A"
        if lo == hi:
            return f"${lo:.2f}"
        return f"${lo:.2f} – ${hi:.2f}"

    @property
    def is_in_stock(self) -> bool:
        """True if at least one active variant has stock > 0."""
        return self.variants.filter(is_active=True, stock__gt=0).exists()

    def get_variant_matrix(self) -> dict:
        """
        Build a variant lookup matrix for HTMX attribute selection.
        Returns: {
            "size|color": {"id": 1, "price": "29.99", "stock": 10, "sku": "..."}
        }
        """
        matrix: dict = {}
        for variant in self.variants.filter(is_active=True).prefetch_related(
            "attribute_values__attribute"
        ):
            key_parts = [
                f"{av.attribute.slug}:{av.slug}"
                for av in variant.attribute_values.all().order_by("attribute__sort_order")
            ]
            matrix_key = "|".join(key_parts)
            matrix[matrix_key] = {
                "id": variant.pk,
                "price": str(variant.price),
                "compare_price": str(variant.compare_price) if variant.compare_price else None,
                "stock": variant.stock,
                "sku": variant.sku,
                "image_url": variant.variant_image.url if variant.variant_image else None,
            }
        return matrix

    def get_available_attribute_values(self, attribute_slug: str) -> models.QuerySet:
        """Return available attribute values for a given attribute on this product."""
        return ProductAttributeValue.objects.filter(
            variants__product=self,
            variants__is_active=True,
            attribute__slug=attribute_slug,
        ).distinct()


# ============================================================
# Product Images
# ============================================================

class ProductImage(models.Model):
    """Multiple images per product, with ordering and primary flag."""

    product: Product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="images",
        verbose_name=_("Product"),
    )
    image: models.ImageField = models.ImageField(
        _("Image"), upload_to="products/images/"
    )
    alt_text: str = models.CharField(_("Alt Text"), max_length=255, blank=True)
    is_primary: bool = models.BooleanField(_("Primary Image"), default=False)
    sort_order: int = models.PositiveIntegerField(_("Sort Order"), default=0)

    class Meta:
        verbose_name = _("Product Image")
        verbose_name_plural = _("Product Images")
        ordering = ["-is_primary", "sort_order"]

    def __str__(self) -> str:
        return f"Image for {self.product.name} (#{self.sort_order})"

    def save(self, *args, **kwargs) -> None:
        # Ensure only one primary image per product
        if self.is_primary:
            ProductImage.objects.filter(
                product=self.product, is_primary=True
            ).exclude(pk=self.pk).update(is_primary=False)
        super().save(*args, **kwargs)


# ============================================================
# Product Attribute & Attribute Values
# ============================================================

class ProductAttribute(models.Model):
    """
    Attribute type definition. Examples: Size, Color, Material.
    Attributes are global and reused across products.
    """

    name: str = models.CharField(_("Name"), max_length=100, unique=True)
    slug: str = models.SlugField(_("Slug"), max_length=100, unique=True, blank=True)
    sort_order: int = models.PositiveIntegerField(_("Sort Order"), default=0)

    # Controls how the attribute is rendered in the UI
    class DisplayType(models.TextChoices):
        BUTTON = "button", _("Button (e.g., Size)")
        COLOR_SWATCH = "color", _("Color Swatch")
        DROPDOWN = "dropdown", _("Dropdown")
        IMAGE = "image", _("Image Swatch")

    display_type: str = models.CharField(
        _("Display Type"),
        max_length=20,
        choices=DisplayType.choices,
        default=DisplayType.BUTTON,
    )

    class Meta:
        verbose_name = _("Product Attribute")
        verbose_name_plural = _("Product Attributes")
        ordering = ["sort_order", "name"]

    def __str__(self) -> str:
        return self.name

    def save(self, *args, **kwargs) -> None:
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)


class ProductAttributeValue(models.Model):
    """
    Specific value for an attribute. Examples:
    - Size → S, M, L, XL, 2XL
    - Color → Red (#FF0000), Navy (#001F5B)
    """

    attribute: ProductAttribute = models.ForeignKey(
        ProductAttribute,
        on_delete=models.CASCADE,
        related_name="values",
        verbose_name=_("Attribute"),
    )
    name: str = models.CharField(_("Name"), max_length=100)
    slug: str = models.SlugField(_("Slug"), max_length=100, blank=True)
    # For color swatches: hex color code or image swatch
    color_hex: str = models.CharField(
        _("Color Hex"),
        max_length=7,
        blank=True,
        help_text=_("Hex color code, e.g. #FF5733"),
    )
    swatch_image: models.ImageField = models.ImageField(
        _("Swatch Image"),
        upload_to="attributes/swatches/",
        blank=True,
        null=True,
    )
    sort_order: int = models.PositiveIntegerField(_("Sort Order"), default=0)

    class Meta:
        verbose_name = _("Attribute Value")
        verbose_name_plural = _("Attribute Values")
        ordering = ["attribute__sort_order", "sort_order", "name"]
        unique_together = [("attribute", "slug")]

    def __str__(self) -> str:
        return f"{self.attribute.name}: {self.name}"

    def save(self, *args, **kwargs) -> None:
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)


# ============================================================
# Product Variant — The SKU-level record (price + stock matrix)
# ============================================================

class ProductVariant(models.Model):
    """
    A specific purchasable combination of attribute values.
    Examples:
      - Classic Tee | Size: L | Color: Navy → SKU: CT-L-NAVY | $29.99 | Stock: 50
      - Classic Tee | Size: XL | Color: Red → SKU: CT-XL-RED | $29.99 | Stock: 0

    This is the core of the "Size/Color Matrix" logic.
    """

    product: Product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="variants",
        verbose_name=_("Product"),
    )
    attribute_values: models.ManyToManyField = models.ManyToManyField(
        ProductAttributeValue,
        related_name="variants",
        verbose_name=_("Attribute Values"),
        blank=True,
    )

    # Pricing
    price: Decimal = models.DecimalField(
        _("Price"),
        max_digits=10,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.00"))],
    )
    compare_price: Optional[Decimal] = models.DecimalField(
        _("Compare Price (Original)"),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_("Original price shown as strikethrough for sale display"),
    )
    cost_price: Optional[Decimal] = models.DecimalField(
        _("Cost Price"),
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text=_("Your cost from Printful/Printify — not shown to customers"),
    )

    # Inventory
    sku: str = models.CharField(
        _("SKU"),
        max_length=255,
        unique=True,
        help_text=_("Unique Stock Keeping Unit identifier"),
    )
    stock: int = models.IntegerField(
        _("Stock"),
        default=0,
        validators=[MinValueValidator(0)],
        help_text=_("Set -1 for unlimited (POD model)"),
    )

    # POD external variant IDs
    printful_variant_id: str = models.CharField(
        _("Printful Variant ID"), max_length=255, blank=True, db_index=True
    )
    printify_variant_id: str = models.CharField(
        _("Printify Variant ID"), max_length=255, blank=True, db_index=True
    )

    # Optional per-variant image (overrides product images)
    variant_image: models.ImageField = models.ImageField(
        _("Variant Image"),
        upload_to="products/variants/",
        blank=True,
        null=True,
        help_text=_("Overrides product image when this variant is selected"),
    )

    # Weight for shipping calculations
    weight_grams: int = models.PositiveIntegerField(
        _("Weight (grams)"), default=0
    )

    is_active: bool = models.BooleanField(_("Active"), default=True)
    created_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)
    updated_at: models.DateTimeField = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Product Variant")
        verbose_name_plural = _("Product Variants")
        ordering = ["product", "sku"]
        indexes = [
            models.Index(fields=["sku"]),
            models.Index(fields=["product", "is_active"]),
            models.Index(fields=["printful_variant_id"]),
            models.Index(fields=["printify_variant_id"]),
        ]

    def __str__(self) -> str:
        attrs = ", ".join(
            f"{av.attribute.name}: {av.name}"
            for av in self.attribute_values.all()
        )
        return f"{self.product.name} [{attrs}] — {self.sku}"

    # ------ Business Logic ------

    @property
    def is_available(self) -> bool:
        """True if variant is active and has stock (or unlimited stock)."""
        return self.is_active and (self.stock > 0 or self.stock == -1)

    @property
    def discount_percentage(self) -> Optional[int]:
        """Calculate discount % if compare_price is set."""
        if self.compare_price and self.compare_price > self.price:
            pct = ((self.compare_price - self.price) / self.compare_price) * 100
            return int(pct)
        return None

    @property
    def display_name(self) -> str:
        """Human-readable variant name: 'Size: L / Color: Navy'"""
        parts = [
            f"{av.attribute.name}: {av.name}"
            for av in self.attribute_values.all().order_by("attribute__sort_order")
        ]
        return " / ".join(parts) if parts else self.sku

    def reserve_stock(self, quantity: int) -> bool:
        """
        Atomically decrement stock. Returns True if successful.
        Uses select_for_update to prevent race conditions.
        """
        if self.stock == -1:  # Unlimited (pure POD model)
            return True
        updated = ProductVariant.objects.filter(
            pk=self.pk, stock__gte=quantity
        ).update(stock=models.F("stock") - quantity)
        return bool(updated)

    def release_stock(self, quantity: int) -> None:
        """Return stock on order cancellation."""
        if self.stock != -1:
            ProductVariant.objects.filter(pk=self.pk).update(
                stock=models.F("stock") + quantity
            )


class ProductReview(models.Model):
    """Customer rating and text review for one product."""

    product: Product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="reviews",
        verbose_name=_("Product"),
    )
    user: Optional[User] = models.ForeignKey(
        User,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="product_reviews",
        verbose_name=_("User"),
    )
    reviewer_name: str = models.CharField(_("Reviewer Name"), max_length=120)
    reviewer_email: str = models.EmailField(_("Reviewer Email"), blank=True)
    rating: int = models.PositiveSmallIntegerField(
        _("Rating"),
        validators=[MinValueValidator(1), MaxValueValidator(5)],
    )
    title: str = models.CharField(_("Title"), max_length=180, blank=True)
    comment: str = models.TextField(_("Comment"))
    is_approved: bool = models.BooleanField(_("Approved"), default=True)
    created_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)
    updated_at: models.DateTimeField = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = _("Product Review")
        verbose_name_plural = _("Product Reviews")
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["product", "is_approved", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.product.name} | {self.reviewer_name} ({self.rating}/5)"


class WishlistItem(models.Model):
    """User wishlist entries for quick re-visit and future checkout."""

    user: User = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="wishlist_items",
        verbose_name=_("User"),
    )
    product: Product = models.ForeignKey(
        Product,
        on_delete=models.CASCADE,
        related_name="wishlisted_by",
        verbose_name=_("Product"),
    )
    created_at: models.DateTimeField = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = _("Wishlist Item")
        verbose_name_plural = _("Wishlist Items")
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "product"],
                name="unique_wishlist_item_per_user_product",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "created_at"]),
        ]

    def __str__(self) -> str:
        return f"{self.user_id}:{self.product_id}"
