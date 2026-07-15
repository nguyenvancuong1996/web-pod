"""
Django settings for POD E-commerce Platform.
Reads ALL sensitive values from environment variables via django-environ.

Architecture: Clean, modular settings following 12-factor app principles.
"""

from datetime import timedelta
from pathlib import Path
from typing import List

import environ
from django.core.exceptions import ImproperlyConfigured

# ============================================================
# Base Directory & Environment Setup
# ============================================================
BASE_DIR = Path(__file__).resolve().parent.parent

# Initialize django-environ
env = environ.Env(
    # type-casted defaults
    DEBUG=(bool, False),
    ALLOWED_HOSTS=(list, ["localhost", "127.0.0.1", "testserver"]),
)

# Read .env file (silently ignored if not present in production)
environ.Env.read_env(BASE_DIR / ".env")


# ============================================================
# Core Security Settings
# ============================================================
SECRET_KEY: str = env("DJANGO_SECRET_KEY")
DEBUG: bool = env("DEBUG")
ALLOWED_HOSTS: List[str] = env("ALLOWED_HOSTS")
APP_ENV: str = env("APP_ENV", default="local" if DEBUG else "production").strip().lower()
IS_LOCAL_ENV: bool = APP_ENV in {"local", "development", "dev"}

# HTTPS Security (enable in production)
if not DEBUG:
    SECURE_SSL_REDIRECT = True
    SESSION_COOKIE_SECURE = True
    CSRF_COOKIE_SECURE = True
    SECURE_BROWSER_XSS_FILTER = True
    SECURE_CONTENT_TYPE_NOSNIFF = True
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SECURE_HSTS_PRELOAD = True


# ============================================================
# Installed Applications
# ============================================================
DJANGO_APPS: List[str] = [
    # django-unfold MUST come before django.contrib.admin
    "unfold",
    "unfold.contrib.filters",
    "unfold.contrib.forms",
    "unfold.contrib.import_export",
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.sites",        # Required by allauth
]

THIRD_PARTY_APPS: List[str] = [
    # Authentication
    "allauth",
    "allauth.account",
    "allauth.socialaccount",
    "allauth.socialaccount.providers.google",
    # HTMX
    "django_htmx",
    # Celery
    "django_celery_beat",
    "django_celery_results",
    "storages",
    # Admin utilities
    "import_export",
    "django_extensions",
    "corsheaders",
]

LOCAL_APPS: List[str] = [
    "customer_auth.apps.CustomerAuthConfig",
    "products.apps.ProductsConfig",
    "orders.apps.OrdersConfig",
    "cart.apps.CartConfig",
    "services",
]

INSTALLED_APPS = DJANGO_APPS + THIRD_PARTY_APPS + LOCAL_APPS


# ============================================================
# Middleware — Order matters!
# ============================================================
MIDDLEWARE: List[str] = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",   # Serve static files
    "core.middleware.SplitSessionMiddleware",
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "core.middleware.UserSessionTrackingMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    # django-allauth: AccountMiddleware required in Django 4.2+
    "allauth.account.middleware.AccountMiddleware",
    # django-htmx: adds request.htmx helper
    "django_htmx.middleware.HtmxMiddleware",
]


# ============================================================
# URL & WSGI/ASGI
# ============================================================
ROOT_URLCONF: str = "core.urls"
WSGI_APPLICATION: str = "core.wsgi.application"
ASGI_APPLICATION: str = "core.asgi.application"


# ============================================================
# Templates — Configured for HTMX partial rendering
# ============================================================
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],  # Global templates directory
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                # Custom context processors
                "cart.context_processors.cart_count",  # Inject cart count globally
                "products.context_processors.pod_category_menu",
            ],
        },
    },
]


# ============================================================
# Database — PostgreSQL via environment variables
# ============================================================
DATABASES = {
    "default": env.db("DATABASE_URL")
    # env.db() parses: postgres://user:pass@host:port/dbname
}
# Enforce PostgreSQL-only policy for this project.
if DATABASES["default"].get("ENGINE") != "django.db.backends.postgresql":
    raise ImproperlyConfigured(
        "Invalid DATABASE_URL: this project supports PostgreSQL only."
    )
# Connection pooling for production
DATABASES["default"]["CONN_MAX_AGE"] = env.int("DB_CONN_MAX_AGE", default=60)


# ============================================================
# Cache — Redis (used for sessions, page fragments, rate limiting)
# ============================================================
REDIS_URL: str = env("REDIS_URL", default="redis://redis:6379/0")

CACHES = {
    "default": {
        "BACKEND": "django.core.cache.backends.redis.RedisCache",
        "LOCATION": REDIS_URL,
        "KEY_PREFIX": "pod_cache",
        "TIMEOUT": 300,  # 5 minutes default TTL
    }
}

# In local DEBUG mode, use DB sessions to avoid redis dependency for admin/login flows.
if DEBUG:
    SESSION_ENGINE = "django.contrib.sessions.backends.db"
else:
    # Use Redis for session storage in non-debug environments.
    SESSION_ENGINE = "django.contrib.sessions.backends.cache"
    SESSION_CACHE_ALIAS = "default"
SESSION_COOKIE_AGE = 60 * 60 * 24 * 14  # 14 days
ADMIN_SESSION_COOKIE_NAME = env(
    "ADMIN_SESSION_COOKIE_NAME",
    default="admin_sessionid",
)


# ============================================================
# Authentication — django-allauth + Google OAuth2
# ============================================================
AUTHENTICATION_BACKENDS = [
    # Standard Django auth (for admin)
    "django.contrib.auth.backends.ModelBackend",
    # allauth specific
    "allauth.account.auth_backends.AuthenticationBackend",
]

# Required by allauth
SITE_ID = 1

# Redirect URLs
LOGIN_URL = "/accounts/login/"
LOGIN_REDIRECT_URL = "/"
LOGOUT_REDIRECT_URL = "/"

# allauth settings
ACCOUNT_EMAIL_REQUIRED = True
ACCOUNT_USERNAME_REQUIRED = False
ACCOUNT_AUTHENTICATION_METHOD = "email"
ACCOUNT_EMAIL_VERIFICATION = "mandatory"
ACCOUNT_LOGIN_ON_EMAIL_CONFIRMATION = True
ACCOUNT_SESSION_REMEMBER = True
EMAIL_OTP_EXPIRY_MINUTES = env.int("EMAIL_OTP_EXPIRY_MINUTES", default=10)

# Google OAuth2 Provider Configuration
SOCIALACCOUNT_PROVIDERS = {
    "google": {
        "APP": {
            "client_id": env("GOOGLE_CLIENT_ID", default=""),
            "secret": env("GOOGLE_CLIENT_SECRET", default=""),
            "key": "",
        },
        "SCOPE": ["profile", "email"],
        "AUTH_PARAMS": {
            "access_type": "online",
        },
        "OAUTH_PKCE_ENABLED": True,
    }
}


# ============================================================
# Static & Media Files
# ============================================================
STATIC_URL = "/static/"
STATIC_ROOT = BASE_DIR / "staticfiles"
STATICFILES_DIRS = [BASE_DIR / "static"]
# WhiteNoise compression for production
STATICFILES_STORAGE = "whitenoise.storage.CompressedManifestStaticFilesStorage"

# Media storage strategy:
# - Local filesystem by default (development)
# - Cloudflare R2 (S3-compatible) when USE_R2_MEDIA=True
USE_R2_MEDIA: bool = env.bool("USE_R2_MEDIA", default=False)

if USE_R2_MEDIA:
    AWS_ACCESS_KEY_ID = env("R2_ACCESS_KEY_ID")
    AWS_SECRET_ACCESS_KEY = env("R2_SECRET_ACCESS_KEY")
    AWS_STORAGE_BUCKET_NAME = env("R2_BUCKET_NAME")
    AWS_S3_REGION_NAME = env("R2_REGION", default="auto")
    AWS_S3_ENDPOINT_URL = env("R2_ENDPOINT_URL")
    AWS_S3_ADDRESSING_STYLE = "virtual"
    AWS_DEFAULT_ACL = None
    AWS_QUERYSTRING_AUTH = False
    AWS_S3_FILE_OVERWRITE = False
    AWS_S3_OBJECT_PARAMETERS = {
        "CacheControl": env(
            "R2_CACHE_CONTROL",
            default="public, max-age=31536000, immutable",
        ),
    }

    # Example: https://media.example.com or
    # https://<accountid>.r2.cloudflarestorage.com/<bucket>
    R2_PUBLIC_BASE_URL = env("R2_PUBLIC_BASE_URL")
    MEDIA_URL = f"{R2_PUBLIC_BASE_URL.rstrip('/')}/"
    DEFAULT_FILE_STORAGE = "storages.backends.s3boto3.S3Boto3Storage"
else:
    MEDIA_URL = "/media/"
    MEDIA_ROOT = BASE_DIR / "media"


# ============================================================
# Password Validation
# ============================================================
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]


# ============================================================
# Internationalization
# ============================================================
LANGUAGE_CODE = "en-us"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True


# ============================================================
# Default Primary Key Field
# ============================================================
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"


# ============================================================
# Celery Configuration — Async Task Queue
# ============================================================
CELERY_BROKER_URL: str = env("REDIS_URL", default="redis://redis:6379/0")
CELERY_RESULT_BACKEND: str = "django-db"         # Store results in DB
CELERY_CACHE_BACKEND = "django-cache"
CELERY_ACCEPT_CONTENT = ["json"]
CELERY_TASK_SERIALIZER = "json"
CELERY_RESULT_SERIALIZER = "json"
CELERY_TIMEZONE = TIME_ZONE
CELERY_TASK_TRACK_STARTED = True
CELERY_TASK_TIME_LIMIT = 30 * 60              # 30 minutes hard limit
CELERY_TASK_SOFT_TIME_LIMIT = 25 * 60         # 25 minutes soft limit
CELERY_BEAT_SCHEDULER = "django_celery_beat.schedulers:DatabaseScheduler"

# Named queues: default for general tasks, fulfillment for Printful/Printify
CELERY_TASK_ROUTES = {
    "orders.tasks.fulfill_order_task": {"queue": "fulfillment"},
}
FULFILLMENT_SYNC_INTERVAL_MINUTES: int = env.int(
    "FULFILLMENT_SYNC_INTERVAL_MINUTES",
    default=5,
)
CELERY_BEAT_SCHEDULE = {
    "sync-fulfilling-orders-every-5-minutes": {
        "task": "orders.tasks.sync_fulfilling_orders_task",
        "schedule": timedelta(minutes=FULFILLMENT_SYNC_INTERVAL_MINUTES),
        "options": {"queue": "default"},
    },
}


# ============================================================
# Stripe Payment Settings
# ============================================================
STRIPE_PUBLISHABLE_KEY: str = env("STRIPE_PUBLISHABLE_KEY", default="")
STRIPE_SECRET_KEY: str = env("STRIPE_SECRET_KEY", default="")
STRIPE_WEBHOOK_SECRET: str = env("STRIPE_WEBHOOK_SECRET", default="")
STRIPE_CURRENCY: str = env("STRIPE_CURRENCY", default="usd")
# Backward compatibility: keep old flag name but prefer ENABLE_LOCAL_FAKE_PAYMENT.
_LEGACY_DEV_FAKE_PAYMENT: bool = env.bool("DEV_FAKE_PAYMENT", default=False)
ENABLE_LOCAL_FAKE_PAYMENT: bool = env.bool(
    "ENABLE_LOCAL_FAKE_PAYMENT",
    default=_LEGACY_DEV_FAKE_PAYMENT,
)
if ENABLE_LOCAL_FAKE_PAYMENT and not IS_LOCAL_ENV:
    raise ImproperlyConfigured(
        "ENABLE_LOCAL_FAKE_PAYMENT is only allowed when APP_ENV is local/development."
    )
# Backward-compatible alias used by existing code paths.
DEV_FAKE_PAYMENT: bool = ENABLE_LOCAL_FAKE_PAYMENT

# Store raw OTP in DB for debugging only (never enable in production).
STORE_PLAIN_OTP_IN_DB: bool = env.bool(
    "STORE_PLAIN_OTP_IN_DB",
    default=DEBUG,
)


# ============================================================
# Printful / Printify POD Fulfillment
# ============================================================
PRINTFUL_API_KEY: str = env("PRINTFUL_API_KEY", default="")
PRINTFUL_STORE_ID: str = env("PRINTFUL_STORE_ID", default="")
PRINTIFY_API_KEY: str = env("PRINTIFY_API_KEY", default="")
PRINTIFY_SHOP_ID: str = env("PRINTIFY_SHOP_ID", default="")

# Active POD provider: "printful" or "printify"
POD_PROVIDER: str = env("POD_PROVIDER", default="printful")


# ============================================================
# Email Configuration
# ============================================================
DEFAULT_FROM_EMAIL = env("DEFAULT_FROM_EMAIL", default="noreply@podstore.com")
if DEBUG:
    # Print emails to console in development
    EMAIL_BACKEND = "django.core.mail.backends.console.EmailBackend"
else:
    EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
    EMAIL_HOST = env("EMAIL_HOST", default="smtp.sendgrid.net")
    EMAIL_PORT = env.int("EMAIL_PORT", default=587)
    EMAIL_USE_TLS = True
    EMAIL_HOST_USER = env("EMAIL_HOST_USER", default="")
    EMAIL_HOST_PASSWORD = env("EMAIL_HOST_PASSWORD", default="")


# ============================================================
# CORS Settings (for potential mobile app / API consumers)
# ============================================================
CORS_ALLOWED_ORIGINS: List[str] = env.list("CORS_ALLOWED_ORIGINS", default=[])
CORS_ALLOW_CREDENTIALS = True


# ============================================================
# django-unfold Admin Theme Configuration
# ============================================================
UNFOLD = {
    "SITE_TITLE": "POD Store Admin",
    "SITE_HEADER": "POD Store",
    "SITE_SUBHEADER": "Print-on-Demand Management",
    "SITE_URL": "/",
    "SITE_ICON": {
        "light": lambda request: "/static/images/logo-light.svg",
        "dark": lambda request: "/static/images/logo-dark.svg",
    },
    "COLORS": {
        "primary": {
            "50": "250 245 255",
            "100": "243 232 255",
            "200": "233 213 255",
            "300": "216 180 254",
            "400": "192 132 252",
            "500": "168 85 247",
            "600": "147 51 234",
            "700": "126 34 206",
            "800": "107 33 168",
            "900": "88 28 135",
            "950": "59 7 100",
        },
    },
    "SIDEBAR": {
        "show_search": True,
        "show_all_applications": False,
        "navigation": [
            {
                "title": "Store Management",
                "items": [
                    {
                        "title": "Products",
                        "icon": "shopping_bag",
                        "link": "/admin/products/product/",
                    },
                    {
                        "title": "Categories",
                        "icon": "category",
                        "link": "/admin/products/category/",
                    },
                ],
            },
            {
                "title": "Order Management",
                "items": [
                    {
                        "title": "Orders",
                        "icon": "receipt_long",
                        "link": "/admin/orders/order/",
                    },
                    {
                        "title": "Fulfillment Queue",
                        "icon": "local_shipping",
                        "link": "/admin/orders/order/fulfillment-queue/",
                    },
                    {
                        "title": "Fulfillment History",
                        "icon": "history",
                        "link": "/admin/orders/order/fulfillment-history/",
                    },
                    {
                        "title": "Fulfillment Submissions",
                        "icon": "send",
                        "link": "/admin/orders/fulfillmentsubmission/",
                    },
                    {
                        "title": "Fulfillment Settings",
                        "icon": "tune",
                        "link": "/admin/orders/fulfillmentsetting/",
                    },
                ],
            },
            {
                "title": "Users",
                "items": [
                    {
                        "title": "Users",
                        "icon": "person",
                        "link": "/admin/auth/user/",
                    },
                ],
            },
        ],
    },
}


# ============================================================
# Logging Configuration
# ============================================================
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "{levelname} {asctime} {module} {process:d} {thread:d} {message}",
            "style": "{",
        },
    },
    "handlers": {
        "console": {
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {
        "handlers": ["console"],
        "level": "INFO",
    },
    "loggers": {
        "django": {
            "handlers": ["console"],
            "level": env("DJANGO_LOG_LEVEL", default="INFO"),
            "propagate": False,
        },
        "celery": {
            "handlers": ["console"],
            "level": "INFO",
            "propagate": False,
        },
        "services": {
            "handlers": ["console"],
            "level": "DEBUG" if DEBUG else "INFO",
            "propagate": False,
        },
    },
}
