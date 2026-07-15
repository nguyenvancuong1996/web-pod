"""
Seed 5 example products with size/color variants for local development.

Usage:
    python manage.py create_example_products
"""

from __future__ import annotations

from decimal import Decimal

from django.core.management.base import BaseCommand
from django.db import transaction

from products.models import (
    Category,
    Product,
    ProductAttribute,
    ProductAttributeValue,
    ProductVariant,
)


class Command(BaseCommand):
    help = "Create 5 example POD products with size/color variants."

    @transaction.atomic
    def handle(self, *args, **options) -> None:
        category_map = self._ensure_base_categories()
        size_attr, _ = ProductAttribute.objects.get_or_create(
            slug="size",
            defaults={
                "name": "Size",
                "display_type": ProductAttribute.DisplayType.BUTTON,
                "sort_order": 1,
            },
        )
        color_attr, _ = ProductAttribute.objects.get_or_create(
            slug="color",
            defaults={
                "name": "Color",
                "display_type": ProductAttribute.DisplayType.COLOR_SWATCH,
                "sort_order": 2,
            },
        )

        size_values = self._ensure_size_values(size_attr)
        color_values = self._ensure_color_values(color_attr)

        product_specs = [
            {
                "name": "Classic Unisex Tee",
                "category_slug": "t-shirts",
                "short_description": "Soft cotton tee for daily wear.",
                "base_price": Decimal("19.99"),
            },
            {
                "name": "Vintage Heavyweight Tee",
                "category_slug": "t-shirts",
                "short_description": "Heavy fabric fit with vintage look.",
                "base_price": Decimal("24.99"),
            },
            {
                "name": "Streetwear Hoodie",
                "category_slug": "hoodie",
                "short_description": "Warm fleece hoodie for urban style.",
                "base_price": Decimal("39.99"),
            },
            {
                "name": "Minimalist Sweatshirt",
                "category_slug": "sweatshirt",
                "short_description": "Clean design, regular fit, midweight.",
                "base_price": Decimal("34.99"),
            },
            {
                "name": "Premium Oversized Tee",
                "category_slug": "t-shirts",
                "short_description": "Relaxed oversized fit with premium touch.",
                "base_price": Decimal("27.99"),
            },
        ]

        created_products = 0
        created_variants = 0

        for spec in product_specs:
            category = category_map[spec["category_slug"]]

            product, product_created = Product.objects.get_or_create(
                name=spec["name"],
                defaults={
                    "category": category,
                    "short_description": spec["short_description"],
                    "description": spec["short_description"],
                    "is_active": True,
                },
            )

            if product.category_id != category.id:
                product.category = category
            product.short_description = spec["short_description"]
            product.description = spec["short_description"]
            product.is_active = True
            product.save()

            if product_created:
                created_products += 1

            for size_slug, size_value in size_values.items():
                for color_slug, color_value in color_values.items():
                    sku = (
                        f"{product.slug.upper()[:8]}-"
                        f"{size_slug.upper()}-{color_slug.upper()[:3]}"
                    )
                    price = spec["base_price"]
                    if size_slug in {"xl", "xxl"}:
                        price += Decimal("2.00")

                    variant, variant_created = ProductVariant.objects.get_or_create(
                        product=product,
                        sku=sku,
                        defaults={
                            "price": price,
                            "compare_price": price + Decimal("5.00"),
                            "stock": 20,
                            "is_active": True,
                        },
                    )
                    variant.price = price
                    variant.compare_price = price + Decimal("5.00")
                    variant.stock = max(variant.stock, 20)
                    variant.is_active = True
                    variant.save()
                    variant.attribute_values.set([size_value, color_value])

                    if variant_created:
                        created_variants += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"Example data ready. Created products: {created_products}, "
                f"created variants: {created_variants}."
            )
        )

    def _ensure_base_categories(self) -> dict[str, Category]:
        apparel, _ = Category.objects.get_or_create(
            slug="apparel",
            defaults={"name": "Apparel", "is_active": True, "sort_order": 20},
        )
        apparel.name = "Apparel"
        apparel.is_active = True
        apparel.save(update_fields=["name", "is_active", "updated_at"])

        category_names = {
            "t-shirts": "T Shirts",
            "hoodie": "Hoodie",
            "sweatshirt": "Sweatshirt",
        }
        mapping: dict[str, Category] = {}
        for order, (slug, name) in enumerate(category_names.items(), start=1):
            category, _ = Category.objects.get_or_create(
                slug=slug,
                defaults={
                    "name": name,
                    "parent": apparel,
                    "is_active": True,
                    "sort_order": order,
                },
            )
            category.name = name
            category.parent = apparel
            category.is_active = True
            category.sort_order = order
            category.save(
                update_fields=["name", "parent", "is_active", "sort_order", "updated_at"]
            )
            mapping[slug] = category
        return mapping

    def _ensure_size_values(
        self,
        attr: ProductAttribute,
    ) -> dict[str, ProductAttributeValue]:
        specs = [
            ("s", "S", 1),
            ("m", "M", 2),
            ("l", "L", 3),
            ("xl", "XL", 4),
        ]
        values: dict[str, ProductAttributeValue] = {}
        for slug, name, sort_order in specs:
            value, _ = ProductAttributeValue.objects.get_or_create(
                attribute=attr,
                slug=slug,
                defaults={"name": name, "sort_order": sort_order},
            )
            value.name = name
            value.sort_order = sort_order
            value.save()
            values[slug] = value
        return values

    def _ensure_color_values(
        self,
        attr: ProductAttribute,
    ) -> dict[str, ProductAttributeValue]:
        specs = [
            ("black", "Black", "#111827", 1),
            ("white", "White", "#F9FAFB", 2),
            ("navy", "Navy", "#1E3A8A", 3),
        ]
        values: dict[str, ProductAttributeValue] = {}
        for slug, name, color_hex, sort_order in specs:
            value, _ = ProductAttributeValue.objects.get_or_create(
                attribute=attr,
                slug=slug,
                defaults={
                    "name": name,
                    "color_hex": color_hex,
                    "sort_order": sort_order,
                },
            )
            value.name = name
            value.color_hex = color_hex
            value.sort_order = sort_order
            value.save()
            values[slug] = value
        return values
