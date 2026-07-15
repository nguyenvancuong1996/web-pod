"""
core/__init__.py

Ensure Celery app is loaded when Django starts,
so that shared_task decorator works correctly.
"""

from .celery import app as celery_app

__all__ = ("celery_app",)
