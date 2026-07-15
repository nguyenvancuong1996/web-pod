"""
Seed POD category taxonomy (parent + child categories).

Usage:
    python manage.py seed_pod_categories
"""

from __future__ import annotations

from dataclasses import dataclass

from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils.text import slugify

from products.models import Category


@dataclass(frozen=True)
class CategoryNode:
    name: str
    description: str
    children: tuple[str, ...]


POD_TAXONOMY: tuple[CategoryNode, ...] = (
    CategoryNode(
        name="Home Decor",
        description="Decor products for home and interior POD collections.",
        children=("Poster",),
    ),
    CategoryNode(
        name="Apparel",
        description="Wearable POD products with size/color variants.",
        children=("T Shirts", "Hoodie", "Sweatshirt", "Wash Tee", "Comfort Colors"),
    ),
    CategoryNode(
        name="Drinkware",
        description="POD drinkware for daily use and gifting.",
        children=("Mugs",),
    ),
    CategoryNode(
        name="Accessories",
        description="POD accessories and add-on products.",
        children=("Tote Bag",),
    ),
)


class Command(BaseCommand):
    help = "Create/update POD category hierarchy."

    @transaction.atomic
    def handle(self, *args, **options) -> None:
        created = 0
        updated = 0

        for index, node in enumerate(POD_TAXONOMY, start=1):
            parent, parent_created = Category.objects.get_or_create(
                slug=slugify(node.name),
                defaults={
                    "name": node.name,
                    "description": node.description,
                    "is_active": True,
                    "sort_order": index * 10,
                },
            )
            if parent_created:
                created += 1
            else:
                parent.name = node.name
                parent.description = node.description
                parent.is_active = True
                parent.sort_order = index * 10
                parent.save(update_fields=["name", "description", "is_active", "sort_order", "updated_at"])
                updated += 1

            for child_index, child_name in enumerate(node.children, start=1):
                child_slug = slugify(child_name)
                child, child_created = Category.objects.get_or_create(
                    slug=child_slug,
                    defaults={
                        "name": child_name,
                        "description": f"{child_name} products in {node.name}.",
                        "parent": parent,
                        "is_active": True,
                        "sort_order": child_index,
                    },
                )
                if child_created:
                    created += 1
                else:
                    child.name = child_name
                    child.parent = parent
                    child.is_active = True
                    child.sort_order = child_index
                    child.save(update_fields=["name", "parent", "is_active", "sort_order", "updated_at"])
                    updated += 1

        self.stdout.write(self.style.SUCCESS(f"POD categories synced. Created: {created}, Updated: {updated}."))
