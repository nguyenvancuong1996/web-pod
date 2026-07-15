"""
Create or update a temporary hardcoded admin account for development.

Usage:
    python manage.py create_temp_admin
"""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand


class Command(BaseCommand):
    help = "Create/update a temporary hardcoded superuser for local development."

    def handle(self, *args, **options) -> None:
        if not settings.DEBUG:
            self.stdout.write(
                self.style.ERROR(
                    "Refusing to create hardcoded admin when DEBUG=False."
                )
            )
            return

        username = "admin_temp"
        email = "admin.temp@local.dev"
        password = "TempAdmin@123456"

        user_model = get_user_model()
        user, created = user_model.objects.get_or_create(
            username=username,
            defaults={
                "email": email,
                "is_staff": True,
                "is_superuser": True,
                "is_active": True,
            },
        )

        user.email = email
        user.is_staff = True
        user.is_superuser = True
        user.is_active = True
        user.set_password(password)
        user.save()

        if created:
            self.stdout.write(
                self.style.SUCCESS(
                    "Created temp admin: username=admin_temp password=TempAdmin@123456"
                )
            )
        else:
            self.stdout.write(
                self.style.SUCCESS(
                    "Updated temp admin password: username=admin_temp password=TempAdmin@123456"
                )
            )
