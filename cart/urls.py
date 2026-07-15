from django.urls import path

from . import views

app_name = "cart"

urlpatterns = [
    path("", views.cart_detail, name="detail"),
    path("buy-now/", views.buy_now_from_detail, name="buy-now"),
    path("update-item/", views.cart_update_item, name="update-item"),
    path("remove-item/", views.cart_remove_item, name="remove-item"),
    path("checkout/", views.checkout_page, name="checkout"),
    path("checkout/submit/", views.checkout_submit, name="checkout-submit"),
    path("hx-post-add-to-cart/", views.hx_post_add_to_cart, name="hx-post-add-to-cart"),
    path("count-badge/", views.cart_count_badge, name="count-badge"),
]
