"""
URL configuration for POD E-commerce Platform.
"""

from django.conf import settings
from django.conf.urls.static import static
from django.contrib import admin
from django.urls import include, path
from django.views.generic import RedirectView

urlpatterns = [
    # Admin panel (django-unfold themed)
    path("admin/", admin.site.urls),
    # Custom auth pages (email+OTP)
    path("auth/", include("customer_auth.urls")),
    # Override allauth login/signup entry points to OTP flow
    path("accounts/login/", RedirectView.as_view(pattern_name="customer_auth:login", permanent=False)),
    path("accounts/signup/", RedirectView.as_view(pattern_name="customer_auth:register", permanent=False)),
    # Authentication (allauth: login, logout, signup, Google OAuth2)
    path("accounts/", include("allauth.urls")),
    # Application routes (to be expanded in Phase 4)
    path("", include("products.urls")),
    path("cart/", include("cart.urls")),
    path("orders/", include("orders.urls")),
]

# Serve media files in development
if settings.DEBUG:
    urlpatterns += static(settings.MEDIA_URL, document_root=settings.MEDIA_ROOT)
    urlpatterns += static(settings.STATIC_URL, document_root=settings.STATIC_ROOT)

    # Django Debug Toolbar (uncomment if installed)
    # import debug_toolbar
    # urlpatterns = [path("__debug__/", include(debug_toolbar.urls))] + urlpatterns
