from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from urllib.parse import urlencode

from django.conf import settings
from django.http import HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _forbidden_response(
    request: HttpRequest,
    *,
    title: str,
    message: str,
    retarget_club_alerts: bool = False,
) -> HttpResponse:
    if _is_htmx(request):
        resp = render(
            request,
            "accounts/partials/auth_error_banner.html",
            {"error_title": title, "error_message": message},
            status=403,
        )
        if retarget_club_alerts:
            resp["HX-Retarget"] = "#club-alerts"
            resp["HX-Reswap"] = "innerHTML"
        return resp
    return render(
        request,
        "accounts/forbidden.html",
        {"error_title": title, "error_message": message},
        status=403,
    )


def _login_redirect(request: HttpRequest) -> HttpResponse:
    query = urlencode({"next": request.get_full_path()})
    return redirect(f"{settings.LOGIN_URL}?{query}")


def api_login_required(*, json_response: bool = False) -> Callable:
    """Protect HTMX/JSON endpoints without returning 302 login-page redirects."""

    def decorator(view_func: Callable) -> Callable:
        @wraps(view_func)
        def _wrapped(request: HttpRequest, *args, **kwargs) -> HttpResponse:
            if not request.user.is_authenticated:
                if json_response:
                    return JsonResponse(
                        {"ok": False, "error": "Authentication required."},
                        status=401,
                    )
                return render(
                    request,
                    "accounts/partials/auth_error_banner.html",
                    {
                        "error_title": "Session expired",
                        "error_message": "Please sign in again to access your synced stats.",
                    },
                    status=403,
                )
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator


def club_admin_required(view_func: Callable) -> Callable:
    """Require Club Lead (is_staff) or Superadmin (is_superuser)."""

    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if not request.user.is_authenticated:
            if _is_htmx(request) or request.method != "GET":
                return _forbidden_response(
                    request,
                    title="Club admin login required",
                    message="Sign in with a Club Lead or Superadmin account to perform this action.",
                    retarget_club_alerts=True,
                )
            return _login_redirect(request)
        if not request.user.is_club_admin:
            return _forbidden_response(
                request,
                title="Club Lead access required",
                message="Your account does not have Club Admin permissions.",
                retarget_club_alerts=True,
            )
        return view_func(request, *args, **kwargs)

    return _wrapped


def superadmin_required(view_func: Callable) -> Callable:
    """Require Superadmin (is_superuser)."""

    @wraps(view_func)
    def _wrapped(request: HttpRequest, *args, **kwargs) -> HttpResponse:
        if not request.user.is_authenticated:
            if _is_htmx(request) or request.method != "GET":
                return _forbidden_response(
                    request,
                    title="Superadmin login required",
                    message="Sign in with a Superadmin account to perform this action.",
                    retarget_club_alerts=True,
                )
            return _login_redirect(request)
        if not request.user.is_superuser:
            return _forbidden_response(
                request,
                title="Superadmin access required",
                message="Only the Superadmin can access this control.",
                retarget_club_alerts=True,
            )
        return view_func(request, *args, **kwargs)

    return _wrapped
