"""
Celery application configuration for POD E-commerce Platform.
Discovers tasks from all INSTALLED_APPS automatically.
"""

import os

from celery import Celery

# Set default Django settings
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "core.settings")

app = Celery("pod_store")

# Load Celery configuration from Django settings (CELERY_ prefix)
app.config_from_object("django.conf:settings", namespace="CELERY")

# Auto-discover tasks.py in all installed apps
app.autodiscover_tasks()


@app.task(bind=True, ignore_result=True)
def debug_task(self) -> None:
    """Health check task — prints request info."""
    print(f"Request: {self.request!r}")
