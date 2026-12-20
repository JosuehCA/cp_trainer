from __future__ import annotations

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, login, logout, update_session_auth_hash
from django.contrib.auth.decorators import login_required
from django.db import transaction
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_http_methods, require_POST

from accounts.forms import (
    ProfileUpdateForm,
    StyledAuthenticationForm,
    StyledPasswordChangeForm,
    TraineeSignupForm,
)
from accounts.models import DEFAULT_ELO_RATING, SiteControl

User = get_user_model()


def _safe_next_url(request: HttpRequest) -> str:
    candidate = (request.POST.get("next") or request.GET.get("next") or "").strip()
    if candidate and url_has_allowed_host_and_scheme(
        url=candidate,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        return candidate
    return settings.LOGIN_REDIRECT_URL


@require_http_methods(["GET", "POST"])
def login_view(request: HttpRequest) -> HttpResponse:
    next_url = _safe_next_url(request)
    if request.user.is_authenticated:
        return redirect(next_url)

    site_control = SiteControl.get_solo()
    if request.method == "POST":
        form = StyledAuthenticationForm(request, data=request.POST)
        if form.is_valid():
            login(request, form.get_user())
            return redirect(next_url)
    else:
        form = StyledAuthenticationForm(request)

    return render(
        request,
        "accounts/login.html",
        {
            "form": form,
            "next": request.POST.get("next") or request.GET.get("next") or "",
            "allow_public_signup": site_control.allow_public_signup,
        },
    )


@require_http_methods(["GET", "POST"])
def signup_view(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect(settings.LOGIN_REDIRECT_URL)

    site_control = SiteControl.get_solo()
    if not site_control.allow_public_signup:
        return render(
            request,
            "accounts/signup.html",
            {"signup_closed": True},
            status=403 if request.method == "POST" else 200,
        )

    if request.method == "POST":
        form = TraineeSignupForm(request.POST)
        if form.is_valid():
            user = form.save()
            login(request, user)
            messages.success(
                request,
                f"Welcome, @{user.username}! Your Elo and puzzle history will now sync across devices.",
            )
            return redirect(settings.LOGIN_REDIRECT_URL)
    else:
        form = TraineeSignupForm()

    return render(
        request,
        "accounts/signup.html",
        {"form": form, "signup_closed": False},
    )


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    logout(request)
    messages.info(request, "You have been logged out.")
    return redirect(settings.LOGOUT_REDIRECT_URL)


@login_required
@require_http_methods(["GET", "POST"])
def account_settings_view(request: HttpRequest) -> HttpResponse:
    profile_form = ProfileUpdateForm(instance=request.user)
    password_form = StyledPasswordChangeForm(request.user)

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip()
        if action == "update_profile":
            profile_form = ProfileUpdateForm(request.POST, instance=request.user)
            if profile_form.is_valid():
                with transaction.atomic():
                    locked = User.objects.select_for_update().get(pk=request.user.pk)
                    if not locked.is_active:
                        logout(request)
                        return redirect("accounts:login")
                    locked.first_name = profile_form.cleaned_data["first_name"]
                    locked.email = profile_form.cleaned_data["email"]
                    locked.save(update_fields=["first_name", "email"])
                messages.success(request, "Profile updated.")
                return redirect("accounts:settings")
        elif action == "change_password":
            password_form = StyledPasswordChangeForm(request.user, request.POST)
            if password_form.is_valid():
                with transaction.atomic():
                    locked = User.objects.select_for_update().get(pk=request.user.pk)
                    if not locked.is_active:
                        logout(request)
                        return redirect("accounts:login")
                    locked.set_password(password_form.cleaned_data["new_password1"])
                    locked.save(update_fields=["password"])
                update_session_auth_hash(request, locked)
                messages.success(request, "Password updated.")
                return redirect("accounts:settings")
        elif action == "reset_rating":
            with transaction.atomic():
                locked = User.objects.select_for_update().get(pk=request.user.pk)
                locked.elo_rating = DEFAULT_ELO_RATING
                locked.save(update_fields=["elo_rating"])
            messages.success(request, f"Rated Elo reset to {DEFAULT_ELO_RATING}.")
            return redirect("accounts:settings")
        elif action == "clear_seen":
            with transaction.atomic():
                locked = User.objects.select_for_update().get(pk=request.user.pk)
                locked.seen_source_ids = []
                locked.save(update_fields=["seen_source_ids"])
            messages.success(request, "Seen problem list cleared.")
            return redirect("accounts:settings")

    return render(
        request,
        "accounts/settings.html",
        {
            "profile_form": profile_form,
            "password_form": password_form,
            "default_elo_rating": DEFAULT_ELO_RATING,
            "seen_count": len(request.user.seen_source_ids or []),
        },
    )
