from django.urls import path

from . import views

app_name = "customer_auth"

urlpatterns = [
    path("", views.auth_home, name="home"),
    path("login/", views.login_view, name="login"),
    path("login/submit/", views.login_submit, name="login-submit"),
    path("register/", views.register_view, name="register"),
    path("register/submit/", views.register_submit, name="register-submit"),
    path("verify-otp/", views.verify_otp_view, name="verify_otp"),
    path("verify-otp/submit/", views.verify_otp_submit, name="verify-otp-submit"),
    path("verify-otp/resend/", views.resend_otp, name="resend-otp"),
    path("profile/", views.profile_view, name="profile"),
    path("password-change/", views.password_change_view, name="password-change"),
    path(
        "notification-preferences/",
        views.notification_preferences_view,
        name="notification-preferences",
    ),
    path("security/sessions/", views.security_sessions_view, name="security-sessions"),
    path(
        "security/sessions/revoke/<str:session_key>/",
        views.revoke_session_view,
        name="revoke-session",
    ),
    path(
        "security/sessions/revoke-other/",
        views.revoke_other_sessions_view,
        name="revoke-other-sessions",
    ),
    path("logout/", views.logout_view, name="logout"),
]
