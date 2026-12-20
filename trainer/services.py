from __future__ import annotations

import random
from dataclasses import dataclass, replace

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone
from django.utils.safestring import SafeString

from trainer.ai.provider import LLMProvider
from trainer.ai.tasks import (
    evaluate_coaching_turn,
    generate_hints_from_source,
    generate_takeaway_from_source,
)
from trainer.config import (
    CURRENT_PROMPT_VERSION,
    DEFAULT_HINT_COUNT,
    MAX_ATTEMPTS,
    MAX_PACK_SIZE,
    MIN_PACK_SIZE,
)
from trainer.models import (
    DailyAIUsage,
    Pack,
    PackPuzzle,
    Puzzle,
    PuzzleReport,
    SourceProblem,
)
from trainer.problem_bank import (
    NoEligibleProblemError,
    ProblemFilter,
    draw_random_source_problem,
    draw_random_source_problems,
    normalize_topics,
)
from trainer.statement_formatter import format_source_problem
from trainer.throttling import effective_daily_ai_budget


class PuzzleNotFoundError(Exception):
    """Raised when a puzzle ID does not exist."""


class PackNotFoundError(Exception):
    """Raised when a pack code does not exist."""


class DailyBudgetExceededError(Exception):
    """Raised when the global daily AI call cap has been reached."""


@dataclass(frozen=True)
class PublicPuzzleDTO:
    id: str
    source_problem_id: int
    platform: str
    platform_label: str
    raw_difficulty: int | None
    normalized_difficulty: int
    title: str
    time_limit: str
    memory_limit: str
    statement_html: SafeString
    constraints_html: SafeString
    input_html: SafeString
    output_html: SafeString
    sample_tests: list[dict[str, str]]
    sample_note_html: SafeString
    brief: str
    blind_mode: bool
    is_rated: bool
    hint_count: int = DEFAULT_HINT_COUNT
    max_attempts: int = MAX_ATTEMPTS


@dataclass(frozen=True)
class ResolutionDTO:
    takeaway: str
    original_url: str
    platform: str
    platform_label: str
    raw_difficulty: int | None
    normalized_difficulty: int
    topics: list[str]


@dataclass(frozen=True)
class AttemptResultDTO:
    attempt_number: int
    status: str
    feedback: str
    missed_aspect: str
    is_finished: bool
    resolution: ResolutionDTO | None


def _to_public_dto(
    puzzle: Puzzle, *, blind_mode: bool = False, is_rated: bool = False
) -> PublicPuzzleDTO:
    src = puzzle.source_problem
    formatted = format_source_problem(src)
    raw_samples = src.sample_tests or []
    samples = [
        {"input": str(s.get("input", "")), "output": str(s.get("output", ""))}
        for s in raw_samples[:3]
        if isinstance(s, dict) and (s.get("input") or s.get("output"))
    ]
    return PublicPuzzleDTO(
        id=puzzle.id,
        source_problem_id=src.id,
        platform=src.platform,
        platform_label=src.platform_badge,
        raw_difficulty=src.raw_difficulty,
        normalized_difficulty=src.normalized_difficulty,
        title=src.title,
        time_limit=formatted.time_limit,
        memory_limit=formatted.memory_limit,
        statement_html=formatted.statement_html,
        constraints_html=formatted.constraints_html,
        input_html=formatted.input_html,
        output_html=formatted.output_html,
        sample_tests=samples,
        sample_note_html=formatted.sample_note_html,
        brief=formatted.preview_text,
        blind_mode=blind_mode,
        is_rated=is_rated,
        hint_count=len(puzzle.hints) if puzzle.hints else DEFAULT_HINT_COUNT,
        max_attempts=MAX_ATTEMPTS,
    )


def _to_resolution_dto(puzzle: Puzzle) -> ResolutionDTO:
    src = puzzle.source_problem
    return ResolutionDTO(
        takeaway=puzzle.takeaway,
        original_url=src.url,
        platform=src.platform,
        platform_label=src.platform_badge,
        raw_difficulty=src.raw_difficulty,
        normalized_difficulty=src.normalized_difficulty,
        topics=list(puzzle.topics or src.topics or []),
    )


def _ensure_within_daily_budget() -> None:
    budget = effective_daily_ai_budget()
    today = timezone.localdate()
    usage = DailyAIUsage.objects.filter(date=today).first()
    total = usage.total_calls if usage is not None else 0
    if total >= budget:
        raise DailyBudgetExceededError(
            "Daily AI quota reached for today. Drawing puzzles and cached hints/reveals still work!"
        )


def _record_ai_usage(kind: str) -> None:
    today = timezone.localdate()
    DailyAIUsage.objects.get_or_create(date=today)
    if kind == "generation":
        DailyAIUsage.objects.filter(date=today).update(
            generation_calls=F("generation_calls") + 1
        )
    else:
        DailyAIUsage.objects.filter(date=today).update(
            coaching_calls=F("coaching_calls") + 1
        )


def _get_or_create_puzzle_for_source(
    source: SourceProblem,
    *,
    prompt_version: str,
) -> tuple[Puzzle, bool]:
    cached = (
        Puzzle.objects.filter(
            source_problem=source,
            prompt_version=prompt_version,
            is_flagged=False,
        )
        .order_by("-created_at")
        .first()
    )
    if cached is not None:
        cached.source_problem = source
        return cached, True

    puzzle = Puzzle.objects.create(
        source_problem=source,
        prompt_version=prompt_version,
        brief=source.title,
        io_format="",
        focus_prompt="",
        cpp_snippet="",
        completed_cpp="",
        hints=[],
        takeaway="",
        rubric={},
        topics=list(source.topics or []),
    )
    return puzzle, False


def _cache_takeaway_and_topics(
    puzzle: Puzzle,
    *,
    takeaway: str,
    topics: list[str],
) -> Puzzle:
    cleaned_takeaway = (takeaway or "").strip()
    normalized = normalize_topics(topics)
    with transaction.atomic():
        locked = (
            Puzzle.objects.select_for_update()
            .select_related("source_problem")
            .get(pk=puzzle.pk)
        )
        update_fields: list[str] = []
        if not (locked.takeaway or "").strip() and cleaned_takeaway:
            locked.takeaway = cleaned_takeaway
            update_fields.append("takeaway")
        if not locked.topics and normalized:
            locked.topics = normalized
            update_fields.append("topics")
        if update_fields:
            locked.save(update_fields=update_fields)

        source = locked.source_problem
        if source.platform == SourceProblem.Platform.ATCODER and not source.topics and normalized:
            source.topics = normalized
            source.save(update_fields=["topics"])

        return locked


def draw_puzzle(
    filters: ProblemFilter,
    *,
    blind_mode: bool = False,
    prompt_version: str = CURRENT_PROMPT_VERSION,
    rng: random.Random | None = None,
) -> tuple[PublicPuzzleDTO, bool]:
    source = draw_random_source_problem(filters, prompt_version=prompt_version, rng=rng)
    puzzle, cache_hit = _get_or_create_puzzle_for_source(
        source,
        prompt_version=prompt_version,
    )
    is_rated = filters.band == "rated"
    return _to_public_dto(puzzle, blind_mode=blind_mode, is_rated=is_rated), cache_hit


def get_public_puzzle(
    puzzle_id: str, *, blind_mode: bool = False, is_rated: bool = False
) -> PublicPuzzleDTO:
    puzzle = Puzzle.objects.select_related("source_problem").filter(pk=puzzle_id).first()
    if puzzle is None:
        raise PuzzleNotFoundError(f"Puzzle '{puzzle_id}' not found.")
    return _to_public_dto(puzzle, blind_mode=blind_mode, is_rated=is_rated)


def get_puzzle_for_hint(puzzle_id: str) -> Puzzle:
    puzzle = Puzzle.objects.filter(pk=puzzle_id).first()
    if puzzle is None:
        raise PuzzleNotFoundError(f"Puzzle '{puzzle_id}' not found.")
    return puzzle


def get_puzzle_with_source(puzzle_id: str) -> Puzzle:
    puzzle = Puzzle.objects.select_related("source_problem").filter(pk=puzzle_id).first()
    if puzzle is None:
        raise PuzzleNotFoundError(f"Puzzle '{puzzle_id}' not found.")
    return puzzle


def has_cached_hint(puzzle_id: str, hint_index: int) -> bool:
    if hint_index not in (1, 2):
        raise ValueError("hint_index must be 1 or 2.")
    puzzle = Puzzle.objects.filter(pk=puzzle_id).only("id", "hints").first()
    if puzzle is None:
        raise PuzzleNotFoundError(f"Puzzle '{puzzle_id}' not found.")
    return len(puzzle.hints or []) >= hint_index


def has_cached_takeaway(puzzle_id: str) -> bool:
    puzzle = Puzzle.objects.filter(pk=puzzle_id).only("id", "takeaway").first()
    if puzzle is None:
        raise PuzzleNotFoundError(f"Puzzle '{puzzle_id}' not found.")
    return bool((puzzle.takeaway or "").strip())


def submit_attempt(
    puzzle_id: str,
    *,
    history: list[dict[str, str]],
    user_answer: str,
    attempt_number: int,
    provider: LLMProvider,
    check_daily_budget: bool = True,
) -> AttemptResultDTO:
    if not (1 <= attempt_number <= MAX_ATTEMPTS):
        raise ValueError(f"attempt_number must be between 1 and {MAX_ATTEMPTS}.")
    cleaned_answer = (user_answer or "").strip()
    if not cleaned_answer:
        raise ValueError("Answer must not be empty.")
    cleaned_answer = cleaned_answer[:2000]

    puzzle = Puzzle.objects.select_related("source_problem").filter(pk=puzzle_id).first()
    if puzzle is None:
        raise PuzzleNotFoundError(f"Puzzle '{puzzle_id}' not found.")

    sanitized_history = [
        {
            "user": str(turn.get("user", ""))[:2000],
            "coach": str(turn.get("coach", ""))[:1000],
        }
        for turn in (history or [])[: MAX_ATTEMPTS - 1]
        if isinstance(turn, dict)
    ]

    needs_takeaway = not bool((puzzle.takeaway or "").strip())

    if check_daily_budget:
        _ensure_within_daily_budget()
    reply = evaluate_coaching_turn(
        puzzle=puzzle,
        history=sanitized_history,
        user_answer=cleaned_answer,
        attempt_number=attempt_number,
        provider=provider,
        include_takeaway=needs_takeaway,
    )
    _record_ai_usage("coaching")

    is_finished = reply.status == "solved" or attempt_number >= MAX_ATTEMPTS
    resolution: ResolutionDTO | None = None
    if is_finished:
        if needs_takeaway:
            reply_takeaway = (getattr(reply, "takeaway", "") or "").strip()
            reply_topics = list(getattr(reply, "topics", []) or [])
            if reply_takeaway:
                puzzle = _cache_takeaway_and_topics(
                    puzzle,
                    takeaway=reply_takeaway,
                    topics=reply_topics,
                )
            else:
                _ensure_within_daily_budget()
                generated = generate_takeaway_from_source(puzzle.source_problem, provider)
                _record_ai_usage("generation")
                puzzle = _cache_takeaway_and_topics(
                    puzzle,
                    takeaway=generated.takeaway,
                    topics=generated.topics,
                )
        resolution = _to_resolution_dto(puzzle)

    return AttemptResultDTO(
        attempt_number=attempt_number,
        status=reply.status,
        feedback=reply.feedback,
        missed_aspect=reply.missed_aspect,
        is_finished=is_finished,
        resolution=resolution,
    )


def get_hint(
    puzzle_id: str,
    hint_index: int,
    *,
    provider: LLMProvider | None = None,
    puzzle: Puzzle | None = None,
    check_daily_budget: bool = True,
) -> str:
    if hint_index not in (1, 2):
        raise ValueError("hint_index must be 1 or 2.")
    active_puzzle = puzzle if puzzle is not None else get_puzzle_for_hint(puzzle_id)

    hints = active_puzzle.hints or []
    if len(hints) >= hint_index:
        return str(hints[hint_index - 1])

    if provider is None:
        raise ValueError("provider is required to generate uncached hints.")

    if check_daily_budget:
        _ensure_within_daily_budget()
    generated = generate_hints_from_source(active_puzzle.source_problem, provider)
    _record_ai_usage("generation")

    with transaction.atomic():
        locked = Puzzle.objects.select_for_update().get(pk=active_puzzle.pk)
        if len(locked.hints or []) < DEFAULT_HINT_COUNT:
            locked.hints = list(generated.hints)
            locked.save(update_fields=["hints"])
        return str(locked.hints[hint_index - 1])


def reveal_puzzle(
    puzzle_id: str,
    *,
    provider: LLMProvider | None = None,
    puzzle: Puzzle | None = None,
    check_daily_budget: bool = True,
) -> ResolutionDTO:
    active_puzzle = puzzle if puzzle is not None else get_puzzle_with_source(puzzle_id)

    if (active_puzzle.takeaway or "").strip():
        return _to_resolution_dto(active_puzzle)

    if provider is None:
        raise ValueError("provider is required to generate an uncached takeaway.")

    if check_daily_budget:
        _ensure_within_daily_budget()
    generated = generate_takeaway_from_source(active_puzzle.source_problem, provider)
    _record_ai_usage("generation")
    active_puzzle = _cache_takeaway_and_topics(
        active_puzzle,
        takeaway=generated.takeaway,
        topics=generated.topics,
    )
    return _to_resolution_dto(active_puzzle)


def report_puzzle(puzzle_id: str, reason: str) -> None:
    valid_reasons = {choice for choice, _ in PuzzleReport.Reason.choices}
    if reason not in valid_reasons:
        raise ValueError(f"Invalid report reason: {reason}")
    puzzle = Puzzle.objects.filter(pk=puzzle_id).first()
    if puzzle is None:
        raise PuzzleNotFoundError(f"Puzzle '{puzzle_id}' not found.")
    with transaction.atomic():
        PuzzleReport.objects.create(puzzle=puzzle, reason=reason)
        if not puzzle.is_flagged:
            puzzle.is_flagged = True
            puzzle.save(update_fields=["is_flagged"])


def preview_pack(
    filters: ProblemFilter,
    *,
    count: int,
    blind_mode: bool,
    rng: random.Random | None = None,
) -> list[PublicPuzzleDTO]:
    if not (MIN_PACK_SIZE <= count <= MAX_PACK_SIZE):
        raise ValueError(f"Pack count must be between {MIN_PACK_SIZE} and {MAX_PACK_SIZE}.")
    # Packs are always practice (unrated) draws; validate pool size before creating Puzzle rows
    effective_band = "all" if filters.band == "rated" else filters.band
    effective_filter = replace(filters, band=effective_band)
    sources = draw_random_source_problems(
        effective_filter,
        count,
        prompt_version=CURRENT_PROMPT_VERSION,
        rng=rng,
    )
    results: list[PublicPuzzleDTO] = []
    for source in sources:
        puzzle, _ = _get_or_create_puzzle_for_source(
            source,
            prompt_version=CURRENT_PROMPT_VERSION,
        )
        results.append(_to_public_dto(puzzle, blind_mode=blind_mode, is_rated=False))
    return results


def swap_pack_slot(
    filters: ProblemFilter,
    *,
    exclude_puzzle_ids: list[str],
    blind_mode: bool,
    rng: random.Random | None = None,
) -> PublicPuzzleDTO:
    existing_source_ids = set(
        Puzzle.objects.filter(pk__in=exclude_puzzle_ids).values_list("source_problem_id", flat=True)
    )
    effective_band = "all" if filters.band == "rated" else filters.band
    step_filter = replace(
        filters,
        band=effective_band,
        exclude_source_ids=set(filters.exclude_source_ids) | existing_source_ids,
    )
    try:
        dto, _ = draw_puzzle(step_filter, blind_mode=blind_mode, rng=rng)
    except NoEligibleProblemError as exc:
        if exc.reason == "exhausted":
            raise NoEligibleProblemError(
                "exhausted",
                "No other matching puzzles are available to swap into this slot. Try widening your filters.",
            ) from exc
        raise
    return dto


def publish_pack(
    title: str,
    puzzle_ids: list[str],
    *,
    blind_mode: bool = False,
    created_by=None,
) -> Pack:
    cleaned_title = (title or "").strip()[:120]
    if not cleaned_title:
        raise ValueError("Pack title must not be empty.")
    deduped_ids = list(dict.fromkeys(pid.strip() for pid in puzzle_ids if pid and pid.strip()))
    if not (MIN_PACK_SIZE <= len(deduped_ids) <= MAX_PACK_SIZE):
        raise ValueError(f"A pack must contain between {MIN_PACK_SIZE} and {MAX_PACK_SIZE} unique puzzles.")
    found = {p.id: p for p in Puzzle.objects.filter(pk__in=deduped_ids)}
    if len(found) != len(deduped_ids):
        raise PuzzleNotFoundError("One or more puzzle IDs do not exist.")
    with transaction.atomic():
        pack = Pack.objects.create(
            title=cleaned_title,
            blind_mode=blind_mode,
            created_by=created_by,
        )
        for pos, pid in enumerate(deduped_ids):
            PackPuzzle.objects.create(pack=pack, puzzle=found[pid], position=pos)
    return pack


def get_pack_view(pack_code: str) -> dict:
    pack = Pack.objects.filter(pk=pack_code).first()
    if pack is None:
        raise PackNotFoundError(f"Pack '{pack_code}' not found.")
    links = (
        PackPuzzle.objects.filter(pack=pack)
        .select_related("puzzle__source_problem")
        .order_by("position")
    )
    return {
        "code": pack.code,
        "title": pack.title,
        "blind_mode": pack.blind_mode,
        "puzzles": [
            _to_public_dto(link.puzzle, blind_mode=pack.blind_mode, is_rated=False)
            for link in links
        ],
    }
