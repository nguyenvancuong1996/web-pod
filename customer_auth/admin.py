from django.contrib import admin
from unfold.admin import ModelAdmin

from .models import CustomerProfile, EmailOTP, UserSession


@admin.register(EmailOTP)
class EmailOTPAdmin(ModelAdmin):
    list_display = [
        "user",
        "purpose",
        "is_used",
        "attempts",
        "expires_at",
        "created_at",
    ]
    list_filter = ["purpose", "is_used", "created_at"]
    search_fields = ["user__email", "user__username", "plain_code"]
    ordering = ["-created_at"]


@admin.register(CustomerProfile)
class CustomerProfileAdmin(ModelAdmin):
    list_display = [
        "user",
        "phone",
        "country",
        "email_order_updates",
        "email_security_alerts",
        "email_marketing_updates",
        "updated_at",
    ]
    search_fields = ["user__email", "user__username", "phone", "city", "country"]
    list_filter = ["country", "email_order_updates", "email_marketing_updates"]
    ordering = ["-updated_at"]


@admin.register(UserSession)
class UserSessionAdmin(ModelAdmin):
    list_display = ["user", "ip_address", "created_at", "last_seen_at"]
    search_fields = ["user__email", "user__username", "ip_address", "session_key"]
    list_filter = ["created_at", "last_seen_at"]
    ordering = ["-last_seen_at"]
