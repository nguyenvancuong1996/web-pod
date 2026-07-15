"""Context processors for product catalog navigation."""

from __future__ import annotations

from typing import Any

from .models import Category


def pod_category_menu(request) -> dict[str, list[dict[str, Any]]]:
    """Build POD category mega-menu grouped by parent category."""

    parents = (
        Category.objects.filter(is_active=True, parent__isnull=True)
        .prefetch_related("children")
        .order_by("sort_order", "name")
    )
    sections: list[dict[str, Any]] = []
    for parent in parents:
        children = sorted(
            [child for child in parent.children.all() if child.is_active],
            key=lambda item: (item.sort_order, item.name),
        )
        sections.append(
            {
                "parent": parent,
                "children": children,
            }
        )
    return {"pod_category_menu": sections}
