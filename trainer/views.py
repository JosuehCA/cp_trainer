from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from django.conf import settings
from django.db import connection
from django.http import Http404, HttpRequest, HttpResponse, JsonResponse
from django.shortcuts import render
from django.views.decorators.http import require_GET, require_POST

from trainer.ai.provider import AIGenerationError, AIRateLimitError, get_default_provider
from trainer.config import (
    ALLOWED_TOPICS,
    DEFAULT_PACK_SIZE,
    DEFAULT_RATING,
    DIFFICULTY_BANDS,
    ELO_K_FACTOR,
    MAX_ATTEMPTS,
    MAX_PACK_SIZE,
    MIN_PACK_SIZE,
)
from trainer.models import PuzzleReport
from trainer.problem_bank import NoEligibleProblemError, ProblemFilter
from trainer.services import (
    DailyBudgetExceededError,
    PackNotFoundError,
    PuzzleNotFoundError,
    draw_puzzle,
    get_hint,
    get_pack_view,
    get_public_puzzle,
    preview_pack,
    publish_pack,
    report_puzzle,
    reveal_puzzle,
    submit_attempt,
    swap_pack_slot,
)
from trainer.throttling import (
    CLIENT_COOKIE_NAME,
    check_ai_request_allowed,
    get_client_ip,
    get_or_create_client_token,
    verify_pack_passphrase,
)

STATIC_TRAINER_DIR = Path(__file__).resolve().parent / "static" / "trainer"

_VALID_PLATFORMS = {"both", "codeforces", "atcoder"}
_VALID_BANDS = {"rated", "all", "warmup", "club_core", "contest_solid", "hard", "custom"}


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


def _parse_int(raw: Any, default: int | None = None) -> int | None:
    if raw is None:
        return default
    text = str(raw).strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        return default


def _parse_bool(raw: Any) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "on", "yes"}


def _parse_exclude_ids(raw: Any) -> set[int]:
    if not raw:
        return set()
    if isinstance(raw, list):
        items = raw
    else:
        text = str(raw).strip()
        if text.startswith("["):
            try:
                loaded = json.loads(text)
                items = loaded if isinstance(loaded, list) else []
            except json.JSONDecodeError:
                items = []
        else:
            items = text.split(",")
    result: set[int] = set()
    for item in items:
        parsed = _parse_int(item)
        if parsed is not None:
            result.add(parsed)
    return result


def _parse_filter_from_post(request: HttpRequest) -> tuple[ProblemFilter, bool]:
    mode = (request.POST.get("mode") or "rated").strip().lower()
    platform = (request.POST.get("platform") or "both").strip().lower()
    if platform not in _VALID_PLATFORMS:
        platform = "both"

    blind_mode = _parse_bool(request.POST.get("blind_mode"))
    exclude_ids = _parse_exclude_ids(request.POST.get("exclude_source_ids"))

    if mode == "rated":
        player_rating = _parse_int(request.POST.get("player_rating"), DEFAULT_RATING)
        return (
            ProblemFilter(
                platform=platform,  # type: ignore[arg-type]
                band="rated",
                player_rating=player_rating,
                exclude_source_ids=exclude_ids,
            ),
            blind_mode,
        )

    band = (request.POST.get("band") or "all").strip().lower()
    if band not in _VALID_BANDS or band == "rated":
        band = "all"
    min_rating = _parse_int(request.POST.get("min_rating"))
    max_rating = _parse_int(request.POST.get("max_rating"))
    if min_rating is not None and max_rating is not None and min_rating > max_rating:
        min_rating, max_rating = max_rating, min_rating
    topic = (request.POST.get("topic") or "").strip().lower() or None
    if topic == "random":
        topic = None

    return (
        ProblemFilter(
            platform=platform,  # type: ignore[arg-type]
            band=band,  # type: ignore[arg-type]
            min_rating=min_rating,
            max_rating=max_rating,
            topic=topic,
            exclude_source_ids=exclude_ids,
        ),
        blind_mode,
    )


def _extract_passphrase(request: HttpRequest) -> str | None:
    header_val = request.headers.get("X-Pack-Passphrase")
    if header_val:
        return header_val
    return request.POST.get("passphrase")


def _throttle_message(reason: str, retry_after: int) -> str:
    if reason == "daily_budget_exceeded":
        return "Today's free-tier AI quota is full. Shared puzzles, hints, and reveals still work!"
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
    blind_mode = _parse_bool(request.GET.get("blind"))
    try:
        puzzle = get_public_puzzle(puzzle_id, blind_mode=blind_mode, is_rated=False)
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc
    ctx = {
        **_base_ui_context(),
        "puzzle": puzzle,
        "is_shared_puzzle": True,
        "attempt_number": 1,
        "history_json": "[]",
    }
    response = render(request, "trainer/shared_puzzle.html", ctx)
    return _attach_client_cookie(response, token, created)


@require_GET
def pack_builder_view(request: HttpRequest) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    ctx = {
        **_base_ui_context(),
        "passphrase_required": bool(getattr(settings, "PACK_ADMIN_PASSPHRASE", "")),
        "min_pack_size": MIN_PACK_SIZE,
        "max_pack_size": MAX_PACK_SIZE,
        "default_pack_size": DEFAULT_PACK_SIZE,
    }
    response = render(request, "trainer/pack_builder.html", ctx)
    return _attach_client_cookie(response, token, created)


@require_GET
def pack_runner_view(request: HttpRequest, pack_code: str) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    try:
        pack_view = get_pack_view(pack_code)
    except PackNotFoundError as exc:
        raise Http404(str(exc)) from exc

    puzzles = pack_view["puzzles"]
    requested_index = _parse_int(request.GET.get("i"), 0) or 0
    current_index = max(0, min(requested_index, len(puzzles) - 1)) if puzzles else 0
    current_puzzle = puzzles[current_index] if puzzles else None

    ctx = {
        **_base_ui_context(),
        "pack": pack_view,
        "pack_puzzles_json": json.dumps(
            [{"id": p.id, "blind_mode": p.blind_mode} for p in puzzles]
        ),
        "current_index": current_index,
        "current_position": current_index + 1,
        "total_puzzles": len(puzzles),
        "puzzle": current_puzzle,
        "attempt_number": 1,
        "history_json": "[]",
        "in_pack": True,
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
    prefetched_id = (request.POST.get("prefetched_puzzle_id") or "").strip()
    filters, blind_mode = _parse_filter_from_post(request)

    if prefetched_id:
        try:
            puzzle = get_public_puzzle(
                prefetched_id,
                blind_mode=blind_mode,
                is_rated=(filters.band == "rated"),
            )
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
        except PuzzleNotFoundError:
            pass

    decision = check_ai_request_allowed(
        token,
        get_client_ip(request),
        check_daily_budget=False,  # Cache hits still work even if daily AI budget is full
    )
    if not decision.allowed:
        response = render(
            request,
            "trainer/partials/error_banner.html",
            {
                "error_title": "Rate limit reached",
                "error_message": _throttle_message(decision.reason, decision.retry_after_seconds),
            },
            status=429,
        )
        return _attach_client_cookie(response, token, created)

    try:
        puzzle, _ = draw_puzzle(
            filters,
            blind_mode=blind_mode,
            provider=get_default_provider(),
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
    except (DailyBudgetExceededError, AIRateLimitError, AIGenerationError) as exc:
        response = render(
            request,
            "trainer/partials/error_banner.html",
            {
                "error_title": "Could not load puzzle",
                "error_message": str(exc),
            },
        )
        return _attach_client_cookie(response, token, created)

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


@require_POST
def api_prefetch_puzzle(request: HttpRequest) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    decision = check_ai_request_allowed(
        token,
        get_client_ip(request),
        check_daily_budget=False,
    )
    if not decision.allowed:
        return _attach_client_cookie(
            JsonResponse({"ok": False, "reason": decision.reason}, status=429),
            token,
            created,
        )

    filters, blind_mode = _parse_filter_from_post(request)
    try:
        puzzle, cache_hit = draw_puzzle(
            filters,
            blind_mode=blind_mode,
            provider=get_default_provider(),
        )
    except (NoEligibleProblemError, DailyBudgetExceededError, AIRateLimitError, AIGenerationError) as exc:
        return _attach_client_cookie(
            JsonResponse({"ok": False, "error": str(exc)}, status=200),
            token,
            created,
        )

    return _attach_client_cookie(
        JsonResponse(
            {
                "ok": True,
                "puzzle_id": puzzle.id,
                "source_problem_id": puzzle.source_problem_id,
                "blind_mode": puzzle.blind_mode,
                "is_rated": puzzle.is_rated,
                "cache_hit": cache_hit,
            }
        ),
        token,
        created,
    )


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
    attempt_number = _parse_int(request.POST.get("attempt_number"), 1) or 1
    draft_answer = (request.POST.get("answer") or "").strip()
    raw_history = request.POST.get("history") or "[]"
    blind_mode = _parse_bool(request.POST.get("blind_mode"))
    is_rated = _parse_bool(request.POST.get("is_rated"))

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

    decision = check_ai_request_allowed(token, get_client_ip(request))
    if not decision.allowed:
        resp = _render_attempt_retry_state(
            request,
            puzzle_id=puzzle_id,
            attempt_number=attempt_number,
            history_json=json.dumps(parsed_history),
            draft_answer=draft_answer,
            blind_mode=blind_mode,
            is_rated=is_rated,
            error_message=_throttle_message(decision.reason, decision.retry_after_seconds),
            status_code=429,
        )
        return _attach_client_cookie(resp, token, created)

    try:
        result = submit_attempt(
            puzzle_id,
            history=parsed_history,
            user_answer=draft_answer,
            attempt_number=attempt_number,
            provider=get_default_provider(),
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
            "outcome_kind": "solved" if result.status == "solved" else "failed",
        },
    )
    return _attach_client_cookie(resp, token, created)


@require_POST
def api_get_hint(request: HttpRequest, puzzle_id: str) -> HttpResponse:
    hint_index = _parse_int(request.POST.get("hint_index"), 1) or 1
    try:
        hint_text = get_hint(puzzle_id, hint_index)
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except ValueError as exc:
        return HttpResponse(str(exc), status=400)

    return render(
        request,
        "trainer/partials/hint_box.html",
        {
            "puzzle_id": puzzle_id,
            "hint_index": hint_index,
            "next_hint_index": hint_index + 1 if hint_index < 2 else None,
            "hint_text": hint_text,
        },
    )


@require_POST
def api_reveal_puzzle(request: HttpRequest, puzzle_id: str) -> HttpResponse:
    blind_mode = _parse_bool(request.POST.get("blind_mode"))
    is_rated = _parse_bool(request.POST.get("is_rated"))
    try:
        resolution = reveal_puzzle(puzzle_id)
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc

    return render(
        request,
        "trainer/partials/resolution_card.html",
        {
            **_base_ui_context(),
            "puzzle_id": puzzle_id,
            "resolution": resolution,
            "blind_mode": blind_mode,
            "is_rated": is_rated,
            "outcome_label": "Solution Revealed",
            "outcome_kind": "revealed",
            "attempt_number": 0,
        },
    )


@require_POST
def api_report_puzzle(request: HttpRequest, puzzle_id: str) -> HttpResponse:
    reason = (request.POST.get("reason") or "").strip()
    try:
        report_puzzle(puzzle_id, reason)
    except PuzzleNotFoundError as exc:
        raise Http404(str(exc)) from exc
    except ValueError as exc:
        return HttpResponse(str(exc), status=400)

    return HttpResponse(
        '<p class="report-thanks" data-reported="1">Thanks—flagged so this puzzle won\'t be served again (no rating penalty).</p>'
    )


@require_POST
def api_pack_preview(request: HttpRequest) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    if not verify_pack_passphrase(_extract_passphrase(request)):
        return _attach_client_cookie(
            render(
                request,
                "trainer/partials/error_banner.html",
                {
                    "error_title": "Club officer passphrase required",
                    "error_message": "Enter the shared club-officer passphrase to build or swap packs.",
                },
                status=403,
            ),
            token,
            created,
        )

    decision = check_ai_request_allowed(
        token,
        get_client_ip(request),
        check_daily_budget=False,
    )
    if not decision.allowed:
        return _attach_client_cookie(
            render(
                request,
                "trainer/partials/error_banner.html",
                {
                    "error_title": "Rate limit reached",
                    "error_message": _throttle_message(
                        decision.reason, decision.retry_after_seconds
                    ),
                },
                status=429,
            ),
            token,
            created,
        )

    filters, blind_mode = _parse_filter_from_post(request)
    if filters.band == "rated":
        filters = ProblemFilter(
            platform=filters.platform,
            band="all",
            topic=filters.topic,
        )
    count = _parse_int(request.POST.get("count"), DEFAULT_PACK_SIZE) or DEFAULT_PACK_SIZE
    title = (request.POST.get("title") or "Club Warm-up Pack").strip()[:120]

    try:
        puzzles = preview_pack(
            filters,
            count=count,
            blind_mode=blind_mode,
            provider=get_default_provider(),
        )
    except (ValueError, NoEligibleProblemError, DailyBudgetExceededError, AIRateLimitError, AIGenerationError) as exc:
        return _attach_client_cookie(
            render(
                request,
                "trainer/partials/error_banner.html",
                {"error_title": "Could not build preview", "error_message": str(exc)},
            ),
            token,
            created,
        )

    resp = render(
        request,
        "trainer/partials/pack_preview.html",
        {
            "title": title,
            "puzzles": puzzles,
            "blind_mode": blind_mode,
            "filter_platform": filters.platform,
            "filter_band": filters.band,
            "filter_topic": filters.topic or "",
            "filter_min": filters.min_rating or "",
            "filter_max": filters.max_rating or "",
        },
    )
    return _attach_client_cookie(resp, token, created)


@require_POST
def api_pack_swap(request: HttpRequest) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    if not verify_pack_passphrase(_extract_passphrase(request)):
        return _attach_client_cookie(
            render(
                request,
                "trainer/partials/error_banner.html",
                {
                    "error_title": "Club officer passphrase required",
                    "error_message": "Invalid passphrase.",
                },
                status=403,
            ),
            token,
            created,
        )

    filters, blind_mode = _parse_filter_from_post(request)
    if filters.band == "rated":
        filters = ProblemFilter(platform=filters.platform, band="all", topic=filters.topic)

    current_ids = [pid.strip() for pid in request.POST.getlist("puzzle_ids") if pid.strip()]
    slot_index = _parse_int(request.POST.get("slot_index"), 0) or 0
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
        "filter_topic": filters.topic or "",
        "filter_min": filters.min_rating or "",
        "filter_max": filters.max_rating or "",
    }

    decision = check_ai_request_allowed(
        token,
        get_client_ip(request),
        check_daily_budget=False,
    )
    if not decision.allowed:
        return _attach_client_cookie(
            render(
                request,
                "trainer/partials/pack_preview.html",
                {
                    **base_ctx,
                    "puzzles": _existing_puzzles(),
                    "swap_error": _throttle_message(
                        decision.reason, decision.retry_after_seconds
                    ),
                },
                status=429,
            ),
            token,
            created,
        )

    try:
        replacement = swap_pack_slot(
            filters,
            exclude_puzzle_ids=current_ids,
            blind_mode=blind_mode,
            provider=get_default_provider(),
        )
    except (NoEligibleProblemError, DailyBudgetExceededError, AIRateLimitError, AIGenerationError) as exc:
        return _attach_client_cookie(
            render(
                request,
                "trainer/partials/pack_preview.html",
                {
                    **base_ctx,
                    "puzzles": _existing_puzzles(),
                    "swap_error": str(exc),
                },
            ),
            token,
            created,
        )

    puzzles = []
    for idx, pid in enumerate(current_ids):
        if idx == slot_index:
            puzzles.append(replacement)
        else:
            puzzles.append(get_public_puzzle(pid, blind_mode=blind_mode, is_rated=False))

    resp = render(
        request,
        "trainer/partials/pack_preview.html",
        {
            **base_ctx,
            "puzzles": puzzles,
        },
    )
    return _attach_client_cookie(resp, token, created)


@require_POST
def api_pack_publish(request: HttpRequest) -> HttpResponse:
    token, created = get_or_create_client_token(request)
    if not verify_pack_passphrase(_extract_passphrase(request)):
        return _attach_client_cookie(
            render(
                request,
                "trainer/partials/error_banner.html",
                {
                    "error_title": "Club officer passphrase required",
                    "error_message": "Invalid passphrase.",
                },
                status=403,
            ),
            token,
            created,
        )

    title = (request.POST.get("title") or "").strip()
    puzzle_ids = request.POST.getlist("puzzle_ids")
    blind_mode = _parse_bool(request.POST.get("blind_mode"))

    try:
        pack = publish_pack(title, puzzle_ids, blind_mode=blind_mode)
    except (ValueError, PuzzleNotFoundError) as exc:
        return _attach_client_cookie(
            render(
                request,
                "trainer/partials/error_banner.html",
                {"error_title": "Could not publish pack", "error_message": str(exc)},
                status=400,
            ),
            token,
            created,
        )

    share_path = f"/pack/{pack.code}"
    resp = render(
        request,
        "trainer/partials/pack_preview.html",
        {
            "published_pack": pack,
            "share_path": share_path,
            "puzzle_count": len(puzzle_ids),
        },
    )
    return _attach_client_cookie(resp, token, created)
