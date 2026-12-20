from __future__ import annotations

from typing import Any

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from accounts.decorators import club_admin_required, superadmin_required
from accounts.models import SiteControl
from club_admin.forms import AdminCreateUserForm, AdminPasswordResetForm, SiteControlForm
from club_admin.services import (
    create_user_by_admin,
    delete_user_by_superadmin,
    get_dashboard_summary,
    get_system_health_snapshot,
    reset_user_password_by_admin,
    set_user_active,
    set_user_admin_role,
    toggle_club_approval,
    update_site_control,
)
from trainer.config import (
    ALLOWED_TOPICS,
    DEFAULT_PACK_SIZE,
    DEFAULT_RATING,
    ELO_K_FACTOR,
    MAX_PACK_SIZE,
    MIN_PACK_SIZE,
)
from trainer.models import Pack
from trainer.problem_bank import NoEligibleProblemError
from trainer.request_parsing import parse_bool, parse_filter_from_post, parse_int
from trainer.services import (
    PuzzleNotFoundError,
    get_public_puzzle,
    preview_pack,
    publish_pack,
    swap_pack_slot,
)

User = get_user_model()


def _is_htmx(request: HttpRequest) -> bool:
    return request.headers.get("HX-Request", "").lower() == "true"


def _base_admin_context(active_tab: str) -> dict[str, Any]:
    return {
        "active_admin_tab": active_tab,
        "allowed_topics": ALLOWED_TOPICS,
        "default_rating": DEFAULT_RATING,
        "elo_k_factor": ELO_K_FACTOR,
    }


def _club_error_response(
    request: HttpRequest,
    *,
    title: str,
    message: str,
    status: int,
) -> HttpResponse:
    if _is_htmx(request):
        resp = render(
            request,
            "accounts/partials/auth_error_banner.html",
            {"error_title": title, "error_message": message},
            status=status,
        )
        resp["HX-Retarget"] = "#club-alerts"
        resp["HX-Reswap"] = "innerHTML"
        return resp
    if status == 404:
        raise Http404(message)
    return render(
        request,
        "accounts/forbidden.html",
        {"error_title": title, "error_message": message},
        status=status,
    )


def _format_validation_error(exc: ValidationError) -> str:
    if hasattr(exc, "messages") and exc.messages:
        return " ".join(exc.messages)
    return str(exc)


@club_admin_required
@require_GET
def dashboard_view(request: HttpRequest) -> HttpResponse:
    health = get_dashboard_summary(include_ai_usage=request.user.is_superuser)
    recent_packs = (
        Pack.objects.select_related("created_by")
        .annotate(puzzle_count=Count("pack_puzzles"))
        .order_by("-created_at")[:5]
    )
    return render(
        request,
        "club_admin/dashboard.html",
        {
            **_base_admin_context("overview"),
            "health": health,
            "recent_packs": recent_packs,
        },
    )


@club_admin_required
@require_GET
def packs_list_view(request: HttpRequest) -> HttpResponse:
    qs = (
        Pack.objects.select_related("created_by")
        .annotate(puzzle_count=Count("pack_puzzles"))
        .order_by("-created_at")
    )
    paginator = Paginator(qs, 25)
    page_obj = paginator.get_page(request.GET.get("page"))
    return render(
        request,
        "club_admin/packs_list.html",
        {
            **_base_admin_context("packs"),
            "page_obj": page_obj,
        },
    )


@club_admin_required
@require_GET
def pack_builder_view(request: HttpRequest) -> HttpResponse:
    return render(
        request,
        "club_admin/pack_builder.html",
        {
            **_base_admin_context("packs"),
            "min_pack_size": MIN_PACK_SIZE,
            "max_pack_size": MAX_PACK_SIZE,
            "default_pack_size": DEFAULT_PACK_SIZE,
        },
    )


@club_admin_required
@require_POST
def api_pack_preview(request: HttpRequest) -> HttpResponse:
    filters, blind_mode = parse_filter_from_post(request, force_practice=True)
    count = parse_int(request.POST.get("count"), DEFAULT_PACK_SIZE) or DEFAULT_PACK_SIZE
    title = (request.POST.get("title") or "Club Warm-up Pack").strip()[:120]

    try:
        puzzles = preview_pack(
            filters,
            count=count,
            blind_mode=blind_mode,
        )
    except (ValueError, NoEligibleProblemError) as exc:
        empty_reason = exc.reason if isinstance(exc, NoEligibleProblemError) else ""
        return render(
            request,
            "trainer/partials/error_banner.html",
            {
                "error_title": "Could not build preview",
                "error_message": str(exc),
                "empty_reason": empty_reason,
            },
        )

    return render(
        request,
        "club_admin/partials/pack_preview.html",
        {
            "title": title,
            "puzzles": puzzles,
            "blind_mode": blind_mode,
            "filter_platform": filters.platform,
            "filter_band": filters.band,
            "filter_topics": list(filters.effective_topics),
            "filter_min": "" if filters.min_rating is None else filters.min_rating,
            "filter_max": "" if filters.max_rating is None else filters.max_rating,
        },
    )


@club_admin_required
@require_POST
def api_pack_swap(request: HttpRequest) -> HttpResponse:
    filters, blind_mode = parse_filter_from_post(request, force_practice=True)
    current_ids = [pid.strip() for pid in request.POST.getlist("puzzle_ids") if pid.strip()]
    slot_index = parse_int(request.POST.get("slot_index"), 0) or 0
    title = (request.POST.get("title") or "Club Warm-up Pack").strip()[:120]

    def _existing_puzzles() -> list:
        out = []
        for pid in current_ids:
            try:
                out.append(get_public_puzzle(pid, blind_mode=blind_mode, is_rated=False))
            except PuzzleNotFoundError:
                continue
        return out

    base_ctx = {
        "title": title,
        "blind_mode": blind_mode,
        "filter_platform": filters.platform,
        "filter_band": filters.band,
        "filter_topics": list(filters.effective_topics),
        "filter_min": "" if filters.min_rating is None else filters.min_rating,
        "filter_max": "" if filters.max_rating is None else filters.max_rating,
    }

    try:
        replacement = swap_pack_slot(
            filters,
            exclude_puzzle_ids=current_ids,
            blind_mode=blind_mode,
        )
    except NoEligibleProblemError as exc:
        return render(
            request,
            "club_admin/partials/pack_preview.html",
            {
                **base_ctx,
                "puzzles": _existing_puzzles(),
                "swap_error": str(exc),
            },
        )

    puzzles = []
    for idx, pid in enumerate(current_ids):
        if idx == slot_index:
            puzzles.append(replacement)
        else:
            puzzles.append(get_public_puzzle(pid, blind_mode=blind_mode, is_rated=False))

    return render(
        request,
        "club_admin/partials/pack_preview.html",
        {
            **base_ctx,
            "puzzles": puzzles,
        },
    )


@club_admin_required
@require_POST
def api_pack_publish(request: HttpRequest) -> HttpResponse:
    title = (request.POST.get("title") or "").strip()
    puzzle_ids = request.POST.getlist("puzzle_ids")
    blind_mode = parse_bool(request.POST.get("blind_mode"))

    try:
        pack = publish_pack(
            title,
            puzzle_ids,
            blind_mode=blind_mode,
            created_by=request.user,
        )
    except (ValueError, PuzzleNotFoundError) as exc:
        return render(
            request,
            "trainer/partials/error_banner.html",
            {"error_title": "Could not publish pack", "error_message": str(exc)},
            status=400,
        )

    share_path = f"/pack/{pack.code}"
    return render(
        request,
        "club_admin/partials/pack_preview.html",
        {
            "published_pack": pack,
            "share_path": share_path,
            "puzzle_count": len(puzzle_ids),
        },
    )


def _filter_users_queryset(query: str, tab: str):
    qs = (
        User.objects.defer("seen_source_ids", "password")
        .order_by("-is_superuser", "-is_staff", "username")
    )
    if tab == "approved":
        qs = qs.filter(is_staff=False, is_superuser=False, is_approved_by_club=True)
    elif tab == "public":
        qs = qs.filter(is_staff=False, is_superuser=False, is_approved_by_club=False)
    elif tab == "admins":
        qs = qs.filter(Q(is_staff=True) | Q(is_superuser=True))
    elif tab == "inactive":
        qs = qs.filter(is_active=False)

    if query:
        qs = qs.filter(
            Q(username__icontains=query)
            | Q(first_name__icontains=query)
            | Q(email__icontains=query)
        )
    return qs


@club_admin_required
@require_GET
def users_list_view(request: HttpRequest) -> HttpResponse:
    query = (request.GET.get("q") or "").strip()
    tab = (request.GET.get("filter") or "all").strip().lower()
    if tab not in {"all", "approved", "public", "admins", "inactive"}:
        tab = "all"

    qs = _filter_users_queryset(query, tab)
    paginator = Paginator(qs, 50)
    page_obj = paginator.get_page(request.GET.get("page"))

    return render(
        request,
        "club_admin/users_list.html",
        {
            **_base_admin_context("users"),
            "page_obj": page_obj,
            "search_query": query,
            "active_filter": tab,
            "create_form": AdminCreateUserForm(),
        },
    )


@club_admin_required
@require_POST
def user_create_view(request: HttpRequest) -> HttpResponse:
    form = AdminCreateUserForm(request.POST)
    if not form.is_valid():
        messages.error(request, "Please fix the errors in the new account form.")
        return redirect("club_admin:users_list")

    make_admin = bool(form.cleaned_data.get("make_admin"))
    try:
        created = create_user_by_admin(
            request.user,
            username=form.cleaned_data["username"],
            password=form.cleaned_data["password"],
            email=form.cleaned_data.get("email", ""),
            first_name=form.cleaned_data.get("first_name", ""),
            is_approved_by_club=bool(form.cleaned_data.get("is_approved_by_club")),
            make_admin=make_admin,
        )
    except PermissionDenied as exc:
        return _club_error_response(
            request, title="Permission denied", message=str(exc), status=403
        )
    except ValidationError as exc:
        messages.error(request, _format_validation_error(exc))
        return redirect("club_admin:users_list")
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("club_admin:users_list")

    messages.success(
        request,
        f"Created {created.role_label.lower()} account @{created.username}.",
    )
    return redirect("club_admin:users_list")


def _render_user_row_or_redirect(request: HttpRequest, target_user, flash_message: str) -> HttpResponse:
    if _is_htmx(request):
        return render(
            request,
            "club_admin/partials/user_row.html",
            {"u": target_user, "row_notice": flash_message},
        )
    messages.success(request, flash_message)
    return redirect("club_admin:users_list")


@club_admin_required
@require_POST
def user_toggle_approval_view(request: HttpRequest, user_id: int) -> HttpResponse:
    raw_val = request.POST.get("value")
    approved = None if raw_val is None else parse_bool(raw_val)
    try:
        target = toggle_club_approval(request.user, user_id, approved=approved)
    except User.DoesNotExist:
        return _club_error_response(request, title="Not found", message="User not found.", status=404)
    except PermissionDenied as exc:
        return _club_error_response(request, title="Permission denied", message=str(exc), status=403)

    status_label = "approved for club access" if target.is_approved_by_club else "marked as public"
    return _render_user_row_or_redirect(request, target, f"@{target.username} {status_label}.")


@club_admin_required
@require_POST
def user_toggle_active_view(request: HttpRequest, user_id: int) -> HttpResponse:
    raw_val = request.POST.get("value")
    if raw_val is None:
        return _club_error_response(
            request, title="Invalid request", message="Missing active state value.", status=400
        )
    is_active = parse_bool(raw_val)
    try:
        target = set_user_active(request.user, user_id, is_active=is_active)
    except User.DoesNotExist:
        return _club_error_response(request, title="Not found", message="User not found.", status=404)
    except PermissionDenied as exc:
        return _club_error_response(request, title="Permission denied", message=str(exc), status=403)

    status_label = "reactivated" if target.is_active else "deactivated (active sessions revoked)"
    return _render_user_row_or_redirect(request, target, f"@{target.username} {status_label}.")


@club_admin_required
@require_POST
def user_reset_password_view(request: HttpRequest, user_id: int) -> HttpResponse:
    form = AdminPasswordResetForm(request.POST)
    if not form.is_valid():
        return _club_error_response(
            request, title="Invalid password", message="Enter a new password.", status=400
        )
    try:
        target = reset_user_password_by_admin(
            request.user,
            user_id,
            new_password=form.cleaned_data["new_password"],
        )
    except User.DoesNotExist:
        return _club_error_response(request, title="Not found", message="User not found.", status=404)
    except PermissionDenied as exc:
        return _club_error_response(request, title="Permission denied", message=str(exc), status=403)
    except ValidationError as exc:
        return _club_error_response(
            request,
            title="Weak password",
            message=_format_validation_error(exc),
            status=400,
        )

    return _render_user_row_or_redirect(
        request,
        target,
        f"Password reset for @{target.username} (existing sessions revoked).",
    )


@superadmin_required
@require_POST
def user_toggle_role_view(request: HttpRequest, user_id: int) -> HttpResponse:
    raw_val = request.POST.get("value")
    if raw_val is None:
        return _club_error_response(
            request, title="Invalid request", message="Missing role value.", status=400
        )
    is_staff = parse_bool(raw_val)
    try:
        target = set_user_admin_role(request.user, user_id, is_staff=is_staff)
    except User.DoesNotExist:
        return _club_error_response(request, title="Not found", message="User not found.", status=404)
    except PermissionDenied as exc:
        return _club_error_response(request, title="Permission denied", message=str(exc), status=403)

    role_msg = "promoted to Club Admin" if target.is_staff else "demoted to Trainee"
    return _render_user_row_or_redirect(request, target, f"@{target.username} {role_msg}.")


@superadmin_required
@require_POST
def user_delete_view(request: HttpRequest, user_id: int) -> HttpResponse:
    try:
        username = delete_user_by_superadmin(request.user, user_id)
    except User.DoesNotExist:
        return _club_error_response(request, title="Not found", message="User not found.", status=404)
    except PermissionDenied as exc:
        return _club_error_response(request, title="Permission denied", message=str(exc), status=403)

    if _is_htmx(request):
        return HttpResponse("")
    messages.success(request, f"Permanently deleted @{username}.")
    return redirect("club_admin:users_list")


@superadmin_required
@require_http_methods(["GET", "POST"])
def system_control_view(request: HttpRequest) -> HttpResponse:
    control = SiteControl.get_solo()
    if request.method == "POST":
        form = SiteControlForm(request.POST)
        if form.is_valid():
            try:
                update_site_control(
                    request.user,
                    ai_access_mode=form.cleaned_data["ai_access_mode"],
                    allow_public_signup=bool(form.cleaned_data.get("allow_public_signup")),
                    daily_ai_budget_override=form.cleaned_data.get("daily_ai_budget_override"),
                )
            except (PermissionDenied, ValueError) as exc:
                return _club_error_response(
                    request,
                    title="Could not update system controls",
                    message=str(exc),
                    status=403 if isinstance(exc, PermissionDenied) else 400,
                )
            messages.success(request, "System controls updated.")
            return redirect("club_admin:system_control")
    else:
        form = SiteControlForm(
            initial={
                "ai_access_mode": control.ai_access_mode,
                "allow_public_signup": control.allow_public_signup,
                "daily_ai_budget_override": control.daily_ai_budget_override,
            }
        )

    health = get_system_health_snapshot(site_control=control)
    return render(
        request,
        "club_admin/system_control.html",
        {
            **_base_admin_context("system"),
            "form": form,
            "health": health,
            "env_daily_budget": getattr(settings, "DAILY_AI_BUDGET", 900),
        },
    )
