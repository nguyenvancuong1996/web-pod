from django.urls import path
from . import views

app_name = "orders"

urlpatterns = [
    path("checkout/success/", views.checkout_success, name="checkout_success"),
    path("checkout/cancel/", views.checkout_cancel, name="checkout_cancel"),
    path("my/", views.my_orders, name="my_orders"),
    path("<str:order_number>/", views.order_detail, name="detail"),
    path("webhook/stripe/", views.stripe_webhook, name="stripe_webhook"),
]
