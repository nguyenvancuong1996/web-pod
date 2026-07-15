from django.urls import path

from . import views

app_name = "products"

urlpatterns = [
    path("", views.product_catalog, name="catalog"),
    path("wishlist/", views.wishlist_page, name="wishlist"),
    path("products/<slug:slug>/", views.product_detail, name="detail"),
    path("products/<slug:slug>/wishlist/", views.toggle_wishlist, name="toggle-wishlist"),
    path("products/<slug:slug>/reviews/", views.submit_review, name="submit-review"),
    path("category/<slug:slug>/", views.category_detail, name="category"),
    path(
        "products/<slug:slug>/hx-get-variant-price/",
        views.hx_get_variant_price,
        name="hx-get-variant-price",
    ),
]
