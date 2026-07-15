"""Custom auth views with OTP-based email verification."""

from __future__ import annotations

from typing import Final

from django.contrib import messages
from django.contrib.auth import (
    get_user_model,
    login,
    logout,
    update_session_auth_hash,
)
from django.contrib.auth.decorators import login_required
from django.contrib.sessions.models import Session
from django.core.mail import send_mail
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_POST, require_http_methods

from .forms import (
    EmailLoginForm,
    NotificationPreferencesForm,
    OTPVerifyForm,
    ProfileUpdateForm,
    RegisterForm,
    StyledPasswordChangeForm,
)
from .models import CustomerProfile, EmailOTP, UserSession

User = get_user_model()

SESSION_KEY_PENDING_USER_ID: Final[str] = "pending_otp_user_id"
DEFAULT_AUTH_BACKEND: Final[str] = "django.contrib.auth.backends.ModelBackend"


def _split_name(full_name: str) -> tuple[str, str]:
    parts = full_name.strip().split()
    if not parts:
        return "", ""
    if len(parts) == 1:
        return parts[0], ""
    return parts[0], " ".join(parts[1:])


def _build_unique_username(email: str) -> str:
    base = email.split("@", 1)[0].replace(".", "_") or "user"
    candidate = base
    suffix = 1
    while User.objects.filter(username=candidate).exists():
        candidate = f"{base}_{suffix}"
        suffix += 1
    return candidate


def _send_otp_email(user: User, otp_code: str) -> None:
    subject = "Mã OTP xác thực tài khoản"
    message = (
        f"Xin chào {user.get_full_name() or user.username},\n\n"
        f"Mã OTP của bạn là: {otp_code}\n"
        "Mã có hiệu lực trong 10 phút.\n\n"
        "Nếu bạn không tạo tài khoản, hãy bỏ qua email này."
    )
    send_mail(
        subject=subject,
        message=message,
        from_email=None,
        recipient_list=[user.email],
        fail_silently=False,
    )


@require_GET
def auth_home(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("products:catalog")
    return redirect("customer_auth:login")


@require_GET
def login_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("products:catalog")
    form = EmailLoginForm()
    return render(request, "auth/login.html", {"form": form})


@require_POST
def login_submit(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("products:catalog")

    form = EmailLoginForm(request.POST)
    if not form.is_valid():
        return render(request, "auth/login.html", {"form": form}, status=400)

    email = form.cleaned_data["email"].strip().lower()
    password = form.cleaned_data["password"]
    user = User.objects.filter(email__iexact=email).first()

    if not user or not user.check_password(password):
        form.add_error(None, "Email hoặc mật khẩu không đúng.")
        return render(request, "auth/login.html", {"form": form}, status=400)

    if not user.is_active:
        request.session[SESSION_KEY_PENDING_USER_ID] = user.pk
        messages.warning(request, "Tài khoản chưa xác thực OTP. Vui lòng xác thực trước khi đăng nhập.")
        return redirect("customer_auth:verify_otp")

    login(request, user, backend=DEFAULT_AUTH_BACKEND)
    return redirect("products:catalog")


@require_GET
def register_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("products:catalog")
    form = RegisterForm()
    return render(request, "auth/register.html", {"form": form})


@require_POST
def register_submit(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("products:catalog")

    form = RegisterForm(request.POST)
    if not form.is_valid():
        return render(request, "auth/register.html", {"form": form}, status=400)

    full_name = form.cleaned_data["full_name"].strip()
    email = form.cleaned_data["email"].strip().lower()
    password = form.cleaned_data["password"]

    existing = User.objects.filter(email__iexact=email).first()
    if existing and existing.is_active:
        form.add_error("email", "Email này đã được sử dụng.")
        return render(request, "auth/register.html", {"form": form}, status=400)

    first_name, last_name = _split_name(full_name)
    if existing:
        user = existing
        user.first_name = first_name
        user.last_name = last_name
        user.set_password(password)
        user.is_active = False
        user.save(update_fields=["first_name", "last_name", "password", "is_active"])
    else:
        user = User.objects.create_user(
            username=_build_unique_username(email),
            email=email,
            password=password,
            first_name=first_name,
            last_name=last_name,
            is_active=False,
        )

    otp, raw_code = EmailOTP.issue(user=user, purpose=EmailOTP.Purpose.SIGNUP)
    _send_otp_email(user=user, otp_code=raw_code)

    request.session[SESSION_KEY_PENDING_USER_ID] = user.pk
    request.session.modified = True
    messages.success(request, f"Đã gửi OTP tới {email}. Vui lòng kiểm tra email.")
    return redirect("customer_auth:verify_otp")


@require_GET
def verify_otp_view(request: HttpRequest) -> HttpResponse:
    pending_user_id = request.session.get(SESSION_KEY_PENDING_USER_ID)
    if not pending_user_id:
        messages.info(request, "Vui lòng đăng ký để nhận OTP xác thực.")
        return redirect("customer_auth:register")

    form = OTPVerifyForm()
    return render(request, "auth/verify_otp.html", {"form": form})


@require_POST
def verify_otp_submit(request: HttpRequest) -> HttpResponse:
    pending_user_id = request.session.get(SESSION_KEY_PENDING_USER_ID)
    if not pending_user_id:
        messages.info(request, "Phiên xác thực đã hết hạn. Vui lòng đăng ký lại.")
        return redirect("customer_auth:register")

    form = OTPVerifyForm(request.POST)
    if not form.is_valid():
        return render(request, "auth/verify_otp.html", {"form": form}, status=400)

    user = User.objects.filter(pk=pending_user_id).first()
    if not user:
        messages.error(request, "Không tìm thấy tài khoản chờ xác thực.")
        return redirect("customer_auth:register")

    otp = user.email_otps.filter(
        purpose=EmailOTP.Purpose.SIGNUP,
        is_used=False,
    ).order_by("-created_at").first()

    if not otp:
        messages.error(request, "Không có OTP hợp lệ. Vui lòng yêu cầu gửi lại OTP.")
        return redirect("customer_auth:verify_otp")

    if otp.is_expired:
        messages.error(request, "OTP đã hết hạn. Vui lòng gửi lại OTP.")
        return redirect("customer_auth:verify_otp")

    code = form.cleaned_data["code"].strip()
    if not otp.verify(code):
        form.add_error("code", "OTP không đúng.")
        return render(request, "auth/verify_otp.html", {"form": form}, status=400)

    otp.mark_used()
    user.is_active = True
    user.save(update_fields=["is_active"])

    try:
        from allauth.account.models import EmailAddress

        EmailAddress.objects.update_or_create(
            user=user,
            email=user.email,
            defaults={"verified": True, "primary": True},
        )
    except Exception:
        pass

    request.session.pop(SESSION_KEY_PENDING_USER_ID, None)
    login(request, user, backend=DEFAULT_AUTH_BACKEND)
    messages.success(request, "Xác thực email thành công. Bạn đã được đăng nhập.")
    return redirect("products:catalog")


@require_POST
def resend_otp(request: HttpRequest) -> HttpResponse:
    pending_user_id = request.session.get(SESSION_KEY_PENDING_USER_ID)
    if not pending_user_id:
        messages.info(request, "Không có phiên OTP. Vui lòng đăng ký lại.")
        return redirect("customer_auth:register")

    user = User.objects.filter(pk=pending_user_id).first()
    if not user:
        messages.error(request, "Không tìm thấy tài khoản chờ xác thực.")
        return redirect("customer_auth:register")

    _, raw_code = EmailOTP.issue(user=user, purpose=EmailOTP.Purpose.SIGNUP)
    _send_otp_email(user=user, otp_code=raw_code)
    messages.success(request, "Đã gửi lại mã OTP mới.")
    return redirect("customer_auth:verify_otp")


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    session_key = request.session.session_key
    if session_key:
        UserSession.objects.filter(session_key=session_key).delete()
    logout(request)
    return redirect(reverse("products:catalog"))


@login_required(login_url="customer_auth:login")
@require_http_methods(["GET", "POST"])
def profile_view(request: HttpRequest) -> HttpResponse:
    """View/update customer profile information."""
    profile, _ = CustomerProfile.objects.get_or_create(user=request.user)
    form = ProfileUpdateForm(
        data=request.POST or None,
        instance=profile,
        user=request.user,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Đã cập nhật thông tin cá nhân.")
        return redirect("customer_auth:profile")
    return render(request, "auth/profile.html", {"form": form})


@login_required(login_url="customer_auth:login")
@require_http_methods(["GET", "POST"])
def password_change_view(request: HttpRequest) -> HttpResponse:
    """Change password for current authenticated user."""
    form = StyledPasswordChangeForm(request.user, request.POST or None)
    if request.method == "POST" and form.is_valid():
        user = form.save()
        update_session_auth_hash(request, user)
        messages.success(request, "Đã đổi mật khẩu thành công.")
        return redirect("customer_auth:password-change")
    return render(request, "auth/password_change.html", {"form": form})


@login_required(login_url="customer_auth:login")
@require_http_methods(["GET", "POST"])
def notification_preferences_view(request: HttpRequest) -> HttpResponse:
    """Manage email notification preferences."""
    profile, _ = CustomerProfile.objects.get_or_create(user=request.user)
    form = NotificationPreferencesForm(
        data=request.POST or None,
        instance=profile,
    )
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Đã cập nhật tùy chọn thông báo.")
        return redirect("customer_auth:notification-preferences")
    return render(request, "auth/notification_preferences.html", {"form": form})


@login_required(login_url="customer_auth:login")
@require_GET
def security_sessions_view(request: HttpRequest) -> HttpResponse:
    """List active tracked sessions for the authenticated user."""
    current_session_key = request.session.session_key or ""
    sessions = list(
        UserSession.objects.filter(user=request.user).order_by("-last_seen_at")
    )
    return render(
        request,
        "auth/security_sessions.html",
        {
            "sessions": sessions,
            "current_session_key": current_session_key,
        },
    )


@login_required(login_url="customer_auth:login")
@require_POST
def revoke_session_view(request: HttpRequest, session_key: str) -> HttpResponse:
    """Revoke one tracked session by key."""
    current_session_key = request.session.session_key or ""
    target = UserSession.objects.filter(user=request.user, session_key=session_key).first()
    if not target:
        messages.error(request, "Không tìm thấy phiên đăng nhập.")
        return redirect("customer_auth:security-sessions")

    Session.objects.filter(session_key=session_key).delete()
    target.delete()

    if session_key == current_session_key:
        messages.info(request, "Phiên hiện tại đã bị đăng xuất.")
        logout(request)
        return redirect("customer_auth:login")

    messages.success(request, "Đã thu hồi phiên đăng nhập.")
    return redirect("customer_auth:security-sessions")


@login_required(login_url="customer_auth:login")
@require_POST
def revoke_other_sessions_view(request: HttpRequest) -> HttpResponse:
    """Revoke all sessions except the current one."""
    current_session_key = request.session.session_key or ""
    targets = UserSession.objects.filter(user=request.user).exclude(
        session_key=current_session_key
    )
    session_keys = list(targets.values_list("session_key", flat=True))
    if session_keys:
        Session.objects.filter(session_key__in=session_keys).delete()
        targets.delete()
        messages.success(request, "Đã đăng xuất tất cả thiết bị khác.")
    else:
        messages.info(request, "Không có phiên nào khác để thu hồi.")
    return redirect("customer_auth:security-sessions")
