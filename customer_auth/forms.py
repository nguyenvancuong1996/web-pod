"""Forms for custom auth and OTP verification flow."""

from __future__ import annotations

from django import forms
from django.contrib.auth.forms import PasswordChangeForm
from django.contrib.auth import get_user_model

from .models import CustomerProfile

User = get_user_model()


class RegisterForm(forms.Form):
    full_name = forms.CharField(max_length=150)
    email = forms.EmailField(max_length=254)
    password = forms.CharField(widget=forms.PasswordInput, min_length=8)
    confirm_password = forms.CharField(widget=forms.PasswordInput, min_length=8)

    def clean_email(self) -> str:
        email = self.cleaned_data["email"].strip().lower()
        return email

    def clean(self) -> dict:
        cleaned_data = super().clean()
        password = cleaned_data.get("password")
        confirm_password = cleaned_data.get("confirm_password")
        if password and confirm_password and password != confirm_password:
            raise forms.ValidationError("Mật khẩu xác nhận không khớp.")
        return cleaned_data


class OTPVerifyForm(forms.Form):
    code = forms.CharField(min_length=6, max_length=6)


class EmailLoginForm(forms.Form):
    email = forms.EmailField(max_length=254)
    password = forms.CharField(widget=forms.PasswordInput)


class ProfileUpdateForm(forms.ModelForm):
    first_name = forms.CharField(max_length=150, required=False)
    last_name = forms.CharField(max_length=150, required=False)
    email = forms.EmailField(max_length=254)

    class Meta:
        model = CustomerProfile
        fields = [
            "phone",
            "address_line1",
            "address_line2",
            "city",
            "state",
            "postal_code",
            "country",
        ]

    def __init__(self, *args, **kwargs):
        self.user = kwargs.pop("user")
        super().__init__(*args, **kwargs)
        self.fields["first_name"].initial = self.user.first_name
        self.fields["last_name"].initial = self.user.last_name
        self.fields["email"].initial = self.user.email

    def clean_email(self) -> str:
        email = self.cleaned_data["email"].strip().lower()
        qs = User.objects.filter(email__iexact=email).exclude(pk=self.user.pk)
        if qs.exists():
            raise forms.ValidationError("Email này đã được sử dụng.")
        return email

    def clean_country(self) -> str:
        return self.cleaned_data["country"].strip().upper()[:2]

    def save(self, commit: bool = True):
        profile = super().save(commit=False)
        self.user.first_name = self.cleaned_data.get("first_name", "").strip()
        self.user.last_name = self.cleaned_data.get("last_name", "").strip()
        self.user.email = self.cleaned_data["email"]
        if commit:
            self.user.save(update_fields=["first_name", "last_name", "email"])
            profile.user = self.user
            profile.save()
        return profile


class StyledPasswordChangeForm(PasswordChangeForm):
    """Password change form with current project styling-friendly fields."""

    old_password = forms.CharField(widget=forms.PasswordInput, label="Mật khẩu hiện tại")
    new_password1 = forms.CharField(widget=forms.PasswordInput, label="Mật khẩu mới")
    new_password2 = forms.CharField(widget=forms.PasswordInput, label="Xác nhận mật khẩu mới")


class NotificationPreferencesForm(forms.ModelForm):
    """Customer email notification preferences."""

    class Meta:
        model = CustomerProfile
        fields = [
            "email_order_updates",
            "email_security_alerts",
            "email_marketing_updates",
        ]
