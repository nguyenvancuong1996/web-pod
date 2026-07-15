"""Custom middleware utilities for core project."""

from __future__ import annotations

import time

from django.conf import settings
from django.contrib.auth.models import AnonymousUser
from django.contrib.sessions.backends.base import UpdateError
from django.contrib.sessions.exceptions import SessionInterrupted
from django.contrib.sessions.middleware import SessionMiddleware
from django.utils import timezone
from django.utils.cache import patch_vary_headers
from django.utils.http import http_date


class SplitSessionMiddleware(SessionMiddleware):
    """
    Keep admin and storefront sessions independent.

    - /admin/* uses ADMIN_SESSION_COOKIE_NAME
    - all other paths use SESSION_COOKIE_NAME
    """

    def _cookie_name_for_request(self, request) -> str:
        if request.path.startswith("/admin"):
            return getattr(settings, "ADMIN_SESSION_COOKIE_NAME", "admin_sessionid")
        return settings.SESSION_COOKIE_NAME

    def process_request(self, request):
        cookie_name = self._cookie_name_for_request(request)
        request._session_cookie_name = cookie_name
        session_key = request.COOKIES.get(cookie_name)
        request.session = self.SessionStore(session_key)

    def process_response(self, request, response):
        try:
            accessed = request.session.accessed
            modified = request.session.modified
            empty = request.session.is_empty()
        except AttributeError:
            return response

        cookie_name = getattr(request, "_session_cookie_name", settings.SESSION_COOKIE_NAME)

        if cookie_name in request.COOKIES and empty:
            response.delete_cookie(
                cookie_name,
                path=settings.SESSION_COOKIE_PATH,
                domain=settings.SESSION_COOKIE_DOMAIN,
                samesite=settings.SESSION_COOKIE_SAMESITE,
            )
            patch_vary_headers(response, ("Cookie",))
        else:
            if accessed:
                patch_vary_headers(response, ("Cookie",))
            if (modified or settings.SESSION_SAVE_EVERY_REQUEST) and not empty:
                if request.session.get_expire_at_browser_close():
                    max_age = None
                    expires = None
                else:
                    max_age = request.session.get_expiry_age()
                    expires = http_date(time.time() + max_age)

                if response.status_code < 500:
                    try:
                        request.session.save()
                    except UpdateError:
                        raise SessionInterrupted(
                            "The request's session was deleted before the request completed."
                        )
                    response.set_cookie(
                        cookie_name,
                        request.session.session_key,
                        max_age=max_age,
                        expires=expires,
                        domain=settings.SESSION_COOKIE_DOMAIN,
                        path=settings.SESSION_COOKIE_PATH,
                        secure=settings.SESSION_COOKIE_SECURE or None,
                        httponly=settings.SESSION_COOKIE_HTTPONLY or None,
                        samesite=settings.SESSION_COOKIE_SAMESITE,
                    )
        return response


class UserSessionTrackingMiddleware:
    """Persist per-user active sessions for security dashboard."""

    def __init__(self, get_response):
        self.get_response = get_response

    @staticmethod
    def _client_ip(request) -> str:
        forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "")
        if forwarded:
            return forwarded.split(",")[0].strip()
        return request.META.get("REMOTE_ADDR", "")

    def __call__(self, request):
        response = self.get_response(request)

        user = getattr(request, "user", AnonymousUser())
        if not user.is_authenticated:
            return response

        # Ensure session key exists before tracking.
        if not request.session.session_key:
            request.session.save()
        session_key = request.session.session_key
        if not session_key:
            return response

        from customer_auth.models import UserSession

        UserSession.objects.update_or_create(
            session_key=session_key,
            defaults={
                "user": user,
                "ip_address": self._client_ip(request) or None,
                "user_agent": request.META.get("HTTP_USER_AGENT", "")[:500],
                "last_seen_at": timezone.now(),
            },
        )
        return response
