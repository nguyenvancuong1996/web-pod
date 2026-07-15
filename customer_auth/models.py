"""OTP verification models for email-based account activation."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import check_password, make_password
from django.db import models
from django.utils import timezone

User = get_user_model()

OTP_EXPIRY_MINUTES_DEFAULT: Final[int] = 10


class EmailOTP(models.Model):
    """One-time password used to verify user email ownership."""

    class Purpose(models.TextChoices):
        SIGNUP = "signup", "Signup"

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="email_otps",
    )
    purpose = models.CharField(max_length=20, choices=Purpose.choices, default=Purpose.SIGNUP)
    code_hash = models.CharField(max_length=255)
    plain_code = models.CharField(max_length=6, blank=True)
    expires_at = models.DateTimeField()
    is_used = models.BooleanField(default=False)
    attempts = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["user", "purpose", "is_used"]),
            models.Index(fields=["expires_at"]),
        ]

    @property
    def is_expired(self) -> bool:
        return timezone.now() >= self.expires_at

    def mark_used(self) -> None:
        self.is_used = True
        self.plain_code = ""
        self.save(update_fields=["is_used", "plain_code"])

    def verify(self, raw_code: str) -> bool:
        if self.is_used or self.is_expired:
            return False
        self.attempts += 1
        self.save(update_fields=["attempts"])
        return check_password(raw_code, self.code_hash)

    @classmethod
    def issue(cls, user: User, purpose: str = Purpose.SIGNUP) -> tuple["EmailOTP", str]:
        import secrets

        raw_code = f"{secrets.randbelow(1_000_000):06d}"
        expiry_minutes = int(getattr(settings, "EMAIL_OTP_EXPIRY_MINUTES", OTP_EXPIRY_MINUTES_DEFAULT))
        instance = cls.objects.create(
            user=user,
            purpose=purpose,
            code_hash=make_password(raw_code),
            plain_code=raw_code if settings.STORE_PLAIN_OTP_IN_DB else "",
            expires_at=timezone.now() + timedelta(minutes=expiry_minutes),
        )
        return instance, raw_code


class CustomerProfile(models.Model):
    """Extended profile fields for authenticated customers."""

    user = models.OneToOneField(
        User,
        on_delete=models.CASCADE,
        related_name="customer_profile",
    )
    phone = models.CharField(max_length=30, blank=True)
    address_line1 = models.CharField(max_length=255, blank=True)
    address_line2 = models.CharField(max_length=255, blank=True)
    city = models.CharField(max_length=100, blank=True)
    state = models.CharField(max_length=100, blank=True)
    postal_code = models.CharField(max_length=20, blank=True)
    country = models.CharField(max_length=2, default="US", blank=True)
    email_order_updates = models.BooleanField(default=True)
    email_security_alerts = models.BooleanField(default=True)
    email_marketing_updates = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-updated_at"]

    def __str__(self) -> str:
        return f"Profile<{self.user_id}>"


class UserSession(models.Model):
    """Tracked authenticated session for account security dashboard."""

    user = models.ForeignKey(
        User,
        on_delete=models.CASCADE,
        related_name="tracked_sessions",
    )
    session_key = models.CharField(max_length=64, unique=True, db_index=True)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    user_agent = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_seen_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-last_seen_at"]
        indexes = [
            models.Index(fields=["user", "last_seen_at"]),
        ]

    def __str__(self) -> str:
        return f"UserSession<{self.user_id}:{self.session_key[:8]}>"
