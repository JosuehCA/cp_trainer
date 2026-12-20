from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import connection
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET, require_POST

from accounts.decorators import api_login_required
from trainer.ai.provider import AIGenerationError, AIRateLimitError, get_default_provider
from trainer.config import (
    ALLOWED_TOPICS,
    DEFAULT_RATING,
    DIFFICULTY_BANDS,
    ELO_K_FACTOR,
    MAX_ATTEMPTS,
)
from trainer.models import PuzzleReport
from trainer.problem_bank import NoEligibleProblemError
from trainer.progress_services import (
    clear_user_seen_sources,
    get_user_pack_progress,
    get_user_puzzle_restore_data,
    get_user_recent_history,
    import_local_progress,
    record_user_puzzle_resolution,
    record_user_seen_source,
    refund_reported_puzzle_elo,
    reset_user_rating,
)
from trainer.request_parsing import parse_bool, parse_filter_from_post, parse_int
from trainer.services import (
    DailyBudgetExceededError,
    PackNotFoundError,
    PuzzleNotFoundError,
    draw_puzzle,
    get_hint,
    get_pack_view,
    get_public_puzzle,
    get_puzzle_for_hint,
    get_puzzle_with_source,
    report_puzzle,
    reveal_puzzle,
    submit_attempt,
)
from trainer.throttling import (
    CLIENT_COOKIE_NAME,
    check_ai_request_allowed,
    get_client_ip,
    get_or_create_client_token,
)

STATIC_TRAINER_DIR = Path(__file__).resolve().parent / "static" / "trainer"


def _attach_client_cookie(response: HttpResponse, token: str, created: bool) -> HttpResponse:
    if created:
        response.set_cookie(
            CLIENT_COOKIE_NAME,
            token,
            max_age=60 * 60 * 24 * 365,
            httponly=True,
            samesite="Lax",
            secure=not settings.DEBUG,
        )
    return response


def _throttle_status(reason: str) -> int:
    if reason == "safe_mode":
        return 503
    if reason == "club_only_cutoff":
        return 403
    return 429


def _throttle_message(reason: str, retry_after: int, *, user: Any = None) -> str:
    if reason == "safe_mode":
        return "AI coaching is temporarily paused (Safe Mode). Drawing puzzles and cached hints/reveals still work!"
    if reason == "club_only_cutoff":
        if user is not None and getattr(user, "is_authenticated", False):
            return (
                "AI coaching is currently limited to approved club members. "
                "Ask a club lead to approve your account—cached hints/reveals still work!"
            )
        return (
            "AI coaching is currently limited to approved club members. "
            "Log in with an approved club account, or browse puzzles and cached solutions."
        )
    if reason == "daily_budget_exceeded":
        return "Today's daily AI quota is full. Drawing puzzles and cached hints/reveals still work!"
    if reason == "ip_rate_limit":
        return f"Club Wi-Fi is busy right now—please retry in ~{retry_after}s."
    return f"Slow down a moment—please wait {retry_after}s before your next AI request."


def _base_ui_context() -> dict[str, Any]:
    return {
        "allowed_topics": ALLOWED_TOPICS,
        "difficulty_bands": DIFFICULTY_BANDS,
        "default_rating": DEFAULT_RATING,
        "elo_k_factor": ELO_K_FACTOR,
        "max_attempts": MAX_ATTEMPTS,
        "report_reasons": PuzzleReport.Reason.choices,
    }


@require_GET
def health_check(request: HttpRequest) -> HttpResponse:
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except Exception:
        return JsonResponse({"status": "error"}, status=503)
    return JsonResponse({"status": "ok"})


@require_GET
def play_home(request: HttpRequest) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    response = render(request, "trainer/play.html", _base_ui_context())
    return _attach_client_cookie(response, token, created)


@require_GET
def shared_puzzle_view(request: HttpRequest, puzzle_id: str) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    blind_mode = parse_bool(request.GET.get("blind"))
    replay_fresh = parse_bool(request.GET.get("fresh"))
    try:
        puzzle = get_public_puzzle(puzzle_id, blind_mode=blind_mode, is_rated=False)
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc

    restored = None
    if request.user.is_authenticated and not replay_fresh:
        restored = get_user_puzzle_restore_data(request.user.pk, puzzle_id)

    replay_fresh_url = f"/p/{puzzle_id}?blind=1&fresh=1" if blind_mode else f"/p/{puzzle_id}?fresh=1"
    ctx = {
        **_base_ui_context(),
        "puzzle": puzzle,
        "is_shared_puzzle": True,
        "attempt_number": 1,
        "history_json": "[]",
        "restored": restored,
        "replay_fresh_url": replay_fresh_url,
    }
    response = render(request, "trainer/shared_puzzle.html", ctx)
    return _attach_client_cookie(response, token, created)


@require_GET
def pack_runner_view(request: HttpRequest, pack_code: str) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    try:
        pack_view = get_pack_view(pack_code)
    except PackNotFoundError as exc:
        raise Http404(str(exc)) from exc

    puzzles = pack_view["puzzles"]
    replay_fresh = parse_bool(request.GET.get("fresh"))
    server_pack_progress: dict[str, dict[str, Any]] = {}

    if request.user.is_authenticated:
        server_pack_progress = get_user_pack_progress(
            request.user.pk, [p.id for p in puzzles]
        )
        if "i" not in request.GET and puzzles:
            for idx, p in enumerate(puzzles):
                if p.id not in server_pack_progress:
                    if idx > 0:
                        return redirect(f"/pack/{pack_code}?i={idx}")
                    break

    requested_index = parse_int(request.GET.get("i"), 0) or 0
    current_index = max(0, min(requested_index, len(puzzles) - 1)) if puzzles else 0
    current_puzzle = puzzles[current_index] if puzzles else None

    restored = None
    if request.user.is_authenticated and current_puzzle is not None and not replay_fresh:
        restored = get_user_puzzle_restore_data(request.user.pk, current_puzzle.id)

    pack_next_url = (
        f"/pack/{pack_code}?i={current_index + 1}"
        if current_index + 1 < len(puzzles)
        else ""
    )
    pack_next_label = (
        f"Next in Pack ({current_index + 2}/{len(puzzles)}) →"
        if pack_next_url
        else "View Pack Summary"
    )
    replay_fresh_url = f"/pack/{pack_code}?i={current_index}&fresh=1"

    ctx = {
        **_base_ui_context(),
        "pack": pack_view,
        "pack_puzzles_json": json.dumps(
            [{"id": p.id, "blind_mode": p.blind_mode} for p in puzzles]
        ),
        "server_pack_progress_json": json.dumps(server_pack_progress),
        "current_index": current_index,
        "current_position": current_index + 1,
        "total_puzzles": len(puzzles),
        "puzzle": current_puzzle,
        "attempt_number": 1,
        "history_json": "[]",
        "in_pack": True,
        "restored": restored,
        "pack_next_url": pack_next_url,
        "pack_next_label": pack_next_label,
        "replay_fresh_url": replay_fresh_url,
    }
    response = render(request, "trainer/pack_runner.html", ctx)
    return _attach_client_cookie(response, token, created)


@require_GET
def manifest_view(request: HttpRequest) -> HttpResponse:
    content = (STATIC_TRAINER_DIR / "manifest.webmanifest").read_text(encoding="utf-8")
    return HttpResponse(content, content_type="application/manifest+json")


@require_GET
def service_worker_view(request: HttpRequest) -> HttpResponse:
    content = (STATIC_TRAINER_DIR / "sw.js").read_text(encoding="utf-8")
    resp = HttpResponse(content, content_type="application/javascript")
    resp["Service-Worker-Allowed"] = "/"
    return resp


@require_POST
def api_next_puzzle(request: HttpRequest) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    if request.user.is_authenticated:
        filters, blind_mode = parse_filter_from_post(
            request,
            override_player_rating=request.user.elo_rating,
            override_exclude_ids=set(request.user.seen_source_ids or []),
        )
    else:
        filters, blind_mode = parse_filter_from_post(request)

    try:
        puzzle, _ = draw_puzzle(
            filters,
            blind_mode=blind_mode,
        )
    except NoEligibleProblemError as exc:
        response = render(
            request,
            "trainer/partials/error_banner.html",
            {
                "error_title": "No matching puzzle right now",
                "error_message": str(exc),
                "empty_reason": exc.reason,
            },
        )
        return _attach_client_cookie(response, token, created)

    if request.user.is_authenticated and puzzle.source_problem_id not in (
        request.user.seen_source_ids or []
    ):
        record_user_seen_source(request.user.pk, puzzle.source_problem_id)

    response = render(
        request,
        "trainer/partials/puzzle_card.html",
        {
            **_base_ui_context(),
            "puzzle": puzzle,
            "attempt_number": 1,
            "history_json": "[]",
        },
    )
    return _attach_client_cookie(response, token, created)


def _render_attempt_retry_state(
    request: HttpRequest,
    *,
    puzzle_id: str,
    attempt_number: int,
    history_json: str,
    draft_answer: str,
    blind_mode: bool,
    is_rated: bool,
    error_message: str,
    status_code: int = 200,
) -> HttpResponse:
    return render(
        request,
        "trainer/partials/coaching_turn.html",
        {
            **_base_ui_context(),
            "puzzle_id": puzzle_id,
            "attempt_number": attempt_number,
            "next_attempt_number": attempt_number,
            "history_json": history_json,
            "draft_answer": draft_answer,
            "blind_mode": blind_mode,
            "is_rated": is_rated,
            "error_message": error_message,
            "is_finished": False,
        },
        status=status_code,
    )


@require_POST
def api_submit_attempt(request: HttpRequest, puzzle_id: str) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    attempt_number = parse_int(request.POST.get("attempt_number"), 1) or 1
    draft_answer = (request.POST.get("answer") or "").strip()
    raw_history = request.POST.get("history") or "[]"
    blind_mode = parse_bool(request.POST.get("blind_mode"))
    is_rated = parse_bool(request.POST.get("is_rated"))
    hints_used = max(0, min(parse_int(request.POST.get("hints_used"), 0) or 0, 2))

    try:
        parsed_history = json.loads(raw_history)
        if not isinstance(parsed_history, list):
            parsed_history = []
    except json.JSONDecodeError:
        parsed_history = []

    if not draft_answer:
        resp = _render_attempt_retry_state(
            request,
            puzzle_id=puzzle_id,
            attempt_number=attempt_number,
            history_json=json.dumps(parsed_history),
            draft_answer="",
            blind_mode=blind_mode,
            is_rated=is_rated,
            error_message="Write your idea (plain English, pseudocode, or math) before submitting.",
        )
        return _attach_client_cookie(resp, token, created)

    decision = check_ai_request_allowed(
        token,
        get_client_ip(request),
        user=request.user,
    )
    if not decision.allowed:
        resp = _render_attempt_retry_state(
            request,
            puzzle_id=puzzle_id,
            attempt_number=attempt_number,
            history_json=json.dumps(parsed_history),
            draft_answer=draft_answer,
            blind_mode=blind_mode,
            is_rated=is_rated,
            error_message=_throttle_message(
                decision.reason,
                decision.retry_after_seconds,
                user=request.user,
            ),
            status_code=_throttle_status(decision.reason),
        )
        return _attach_client_cookie(resp, token, created)

    try:
        result = submit_attempt(
            puzzle_id,
            history=parsed_history,
            user_answer=draft_answer,
            attempt_number=attempt_number,
            provider=get_default_provider(),
            check_daily_budget=False,
        )
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except ValueError as exc:
        resp = _render_attempt_retry_state(
            request,
            puzzle_id=puzzle_id,
            attempt_number=min(max(attempt_number, 1), MAX_ATTEMPTS),
            history_json=json.dumps(parsed_history),
            draft_answer=draft_answer,
            blind_mode=blind_mode,
            is_rated=is_rated,
            error_message=str(exc),
        )
        return _attach_client_cookie(resp, token, created)
    except (DailyBudgetExceededError, AIRateLimitError, AIGenerationError) as exc:
        resp = _render_attempt_retry_state(
            request,
            puzzle_id=puzzle_id,
            attempt_number=attempt_number,
            history_json=json.dumps(parsed_history),
            draft_answer=draft_answer,
            blind_mode=blind_mode,
            is_rated=is_rated,
            error_message=f"{exc} Your draft was kept—tap Submit to retry.",
        )
        return _attach_client_cookie(resp, token, created)

    updated_history = [
        *parsed_history,
        {
            "user": draft_answer,
            "coach": result.feedback,
            "status": result.status,
            "attempt": result.attempt_number,
        },
    ]

    outcome_kind = "solved" if result.status == "solved" else "failed"
    sync_result = None
    if result.is_finished and request.user.is_authenticated:
        sync_result = record_user_puzzle_resolution(
            request.user.pk,
            puzzle_id,
            outcome_kind=outcome_kind,
            attempt_number=result.attempt_number,
            hints_used=hints_used,
            is_rated=is_rated,
        )

    resp = render(
        request,
        "trainer/partials/coaching_turn.html",
        {
            **_base_ui_context(),
            "puzzle_id": puzzle_id,
            "user_answer": draft_answer,
            "result": result,
            "attempt_number": result.attempt_number,
            "next_attempt_number": min(result.attempt_number + 1, MAX_ATTEMPTS),
            "history": updated_history,
            "history_json": json.dumps(updated_history),
            "blind_mode": blind_mode,
            "is_rated": is_rated,
            "is_finished": result.is_finished,
            "resolution": result.resolution,
            "outcome_label": (
                f"Solved in {result.attempt_number} attempt"
                + ("" if result.attempt_number == 1 else "s")
                if result.status == "solved"
                else "Round complete — solution revealed"
            ),
            "outcome_kind": outcome_kind,
            "sync_result": sync_result,
        },
    )
    return _attach_client_cookie(resp, token, created)


@require_POST
def api_get_hint(request: HttpRequest, puzzle_id: str) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    hint_index = parse_int(request.POST.get("hint_index"), 1) or 1
    if hint_index not in (1, 2):
        return _attach_client_cookie(
            HttpResponse("hint_index must be 1 or 2.", status=400), token, created
        )
    try:
        puzzle = get_puzzle_for_hint(puzzle_id)
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc

    cached = len(puzzle.hints or []) >= hint_index
    if not cached:
        decision = check_ai_request_allowed(
            token,
            get_client_ip(request),
            user=request.user,
        )
        if not decision.allowed:
            resp = render(
                request,
                "trainer/partials/error_banner.html",
                {
                    "error_title": "Hint paused",
                    "error_message": _throttle_message(
                        decision.reason,
                        decision.retry_after_seconds,
                        user=request.user,
                    ),
                },
                status=_throttle_status(decision.reason),
            )
            return _attach_client_cookie(resp, token, created)

    try:
        hint_text = get_hint(
            puzzle_id,
            hint_index,
            provider=None if cached else get_default_provider(),
            puzzle=puzzle,
            check_daily_budget=False,
        )
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except ValueError as exc:
        return _attach_client_cookie(HttpResponse(str(exc), status=400), token, created)
    except (DailyBudgetExceededError, AIRateLimitError, AIGenerationError) as exc:
        resp = render(
            request,
            "trainer/partials/error_banner.html",
            {
                "error_title": "Could not load hint",
                "error_message": str(exc),
            },
        )
        return _attach_client_cookie(resp, token, created)

    resp = render(
        request,
        "trainer/partials/hint_box.html",
        {
            "puzzle_id": puzzle_id,
            "hint_index": hint_index,
            "next_hint_index": hint_index + 1 if hint_index < 2 else None,
            "hint_text": hint_text,
        },
    )
    return _attach_client_cookie(resp, token, created)


@require_POST
def api_reveal_puzzle(request: HttpRequest, puzzle_id: str) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    blind_mode = parse_bool(request.POST.get("blind_mode"))
    is_rated = parse_bool(request.POST.get("is_rated"))
    hints_used = max(0, min(parse_int(request.POST.get("hints_used"), 0) or 0, 2))
    try:
        puzzle = get_puzzle_with_source(puzzle_id)
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc

    cached = bool((puzzle.takeaway or "").strip())
    if not cached:
        decision = check_ai_request_allowed(
            token,
            get_client_ip(request),
            user=request.user,
        )
        if not decision.allowed:
            resp = render(
                request,
                "trainer/partials/error_banner.html",
                {
                    "error_title": "Reveal paused",
                    "error_message": _throttle_message(
                        decision.reason,
                        decision.retry_after_seconds,
                        user=request.user,
                    ),
                },
                status=_throttle_status(decision.reason),
            )
            return _attach_client_cookie(resp, token, created)

    try:
        resolution = reveal_puzzle(
            puzzle_id,
            provider=None if cached else get_default_provider(),
            puzzle=puzzle,
            check_daily_budget=False,
        )
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except (DailyBudgetExceededError, AIRateLimitError, AIGenerationError) as exc:
        resp = render(
            request,
            "trainer/partials/error_banner.html",
            {
                "error_title": "Could not reveal solution",
                "error_message": str(exc),
            },
        )
        return _attach_client_cookie(resp, token, created)

    sync_result = None
    if request.user.is_authenticated:
        sync_result = record_user_puzzle_resolution(
            request.user.pk,
            puzzle_id,
            outcome_kind="revealed",
            attempt_number=0,
            hints_used=hints_used,
            is_rated=is_rated,
            puzzle=puzzle,
        )

    resp = render(
        request,
        "trainer/partials/reveal_response.html",
        {
            **_base_ui_context(),
            "puzzle_id": puzzle_id,
            "resolution": resolution,
            "blind_mode": blind_mode,
            "is_rated": is_rated,
            "outcome_label": "Solution Revealed",
            "outcome_kind": "revealed",
            "attempt_number": 0,
            "sync_result": sync_result,
        },
    )
    return _attach_client_cookie(resp, token, created)


@require_POST
def api_report_puzzle(request: HttpRequest, puzzle_id: str) -> HttpResponse:
    reason = (request.POST.get("reason") or "").strip()
    try:
        report_puzzle(puzzle_id, reason)
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except ValueError as exc:
        return HttpResponse(str(exc), status=400)

    oob_rating = ""
    if request.user.is_authenticated:
        refunded_rating = refund_reported_puzzle_elo(request.user.pk, puzzle_id)
        if refunded_rating is not None:
            oob_rating = (
                f'<strong id="nav-rating-val" hx-swap-oob="outerHTML">{refunded_rating}</strong>'
            )

    return HttpResponse(
        '<p class="report-thanks" data-reported="1">'
        "Thanks—flagged so this puzzle won't be served again (no rating penalty)."
        "</p>"
        + oob_rating
    )


def _render_history_dialog_body(
    request: HttpRequest,
    *,
    include_nav_oob: bool = False,
    refresh_user: bool = False,
) -> HttpResponse:
    if refresh_user:
        request.user.refresh_from_db(fields=["elo_rating", "total_solved", "seen_source_ids"])
    return render(
        request,
        "trainer/partials/history_dialog_body.html",
        {
            "default_rating": DEFAULT_RATING,
            "elo_rating": request.user.elo_rating,
            "total_solved": request.user.total_solved,
            "seen_count": len(request.user.seen_source_ids or []),
            "history_items": get_user_recent_history(request.user.pk, limit=30),
            "include_nav_oob": include_nav_oob,
        },
    )


@api_login_required()
@require_GET
def api_me_history(request: HttpRequest) -> HttpResponse:
    return _render_history_dialog_body(request, include_nav_oob=False, refresh_user=False)


@api_login_required()
@require_POST
def api_me_reset_rating(request: HttpRequest) -> HttpResponse:
    reset_user_rating(request.user.pk)
    return _render_history_dialog_body(request, include_nav_oob=True, refresh_user=True)


@api_login_required()
@require_POST
def api_me_clear_seen(request: HttpRequest) -> HttpResponse:
    clear_user_seen_sources(request.user.pk)
    return _render_history_dialog_body(request, include_nav_oob=False, refresh_user=True)


@api_login_required(json_response=True)
@require_POST
def api_me_import_local(request: HttpRequest) -> HttpResponse:
    try:
        payload = json.loads(request.body.decode("utf-8") or "{}")
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"ok": False, "error": "Invalid JSON body."}, status=400)

    try:
        result = import_local_progress(request.user.pk, payload)
    except ValueError as exc:
        return JsonResponse({"ok": False, "error": str(exc)}, status=400)

    return JsonResponse(result)
