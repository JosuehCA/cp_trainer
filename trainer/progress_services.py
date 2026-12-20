from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

from django.contrib.auth import get_user_model
from django.db import transaction

from accounts.models import MAX_SEEN_SOURCE_IDS
from trainer.config import DEFAULT_HINT_COUNT, DEFAULT_RATING, ELO_K_FACTOR, MAX_ATTEMPTS
from trainer.models import Puzzle, UserPuzzleProgress
from trainer.services import ResolutionDTO, _to_resolution_dto

User = get_user_model()

VALID_OUTCOMES = {
    UserPuzzleProgress.Outcome.SOLVED,
    UserPuzzleProgress.Outcome.FAILED,
    UserPuzzleProgress.Outcome.REVEALED,
}
MAX_IMPORT_HISTORY_ENTRIES = 500
MAX_IMPORT_ELO = 3500
MAX_IMPORT_SOLVED = 100_000
MAX_ELO_RATING = 32767


@dataclass(frozen=True)
class ResolutionSyncDTO:
    elo_delta: int
    new_rating: int
    total_solved: int
    already_recorded: bool


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, value))


def _append_seen_source(existing: list[Any] | None, source_problem_id: int) -> list[int]:
    cleaned: list[int] = []
    seen_set: set[int] = set()
    for item in existing or []:
        try:
            num = int(item)
        except (TypeError, ValueError):
            continue
        if num > 0 and num not in seen_set:
            seen_set.add(num)
            cleaned.append(num)
    if source_problem_id > 0 and source_problem_id not in seen_set:
        cleaned.append(source_problem_id)
    if len(cleaned) > MAX_SEEN_SOURCE_IDS:
        cleaned = cleaned[-MAX_SEEN_SOURCE_IDS:]
    return cleaned


def compute_elo_delta(
    player_rating: int,
    puzzle_rating: int,
    outcome_kind: str,
    attempt_number: int,
    hints_used: int,
) -> int:
    """Match client JS Elo formula exactly (half-up rounding like Math.round)."""
    score = 0.0
    if outcome_kind == UserPuzzleProgress.Outcome.SOLVED:
        base_by_attempt = {1: 1.0, 2: 0.75, 3: 0.5}
        clamped_hints = _clamp(hints_used, 0, DEFAULT_HINT_COUNT)
        score = base_by_attempt.get(attempt_number, 0.5) - 0.15 * clamped_hints
        score = max(0.1, score)
    expected = 1.0 / (1.0 + math.pow(10.0, (puzzle_rating - player_rating) / 400.0))
    return math.floor(ELO_K_FACTOR * (score - expected) + 0.5)


def record_user_seen_source(user_id: int, source_problem_id: int) -> None:
    if source_problem_id <= 0:
        return
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user_id)
        updated = _append_seen_source(user.seen_source_ids, source_problem_id)
        if updated != (user.seen_source_ids or []):
            user.seen_source_ids = updated
            user.save(update_fields=["seen_source_ids"])


def record_user_puzzle_resolution(
    user_id: int,
    puzzle_id: str,
    *,
    outcome_kind: str,
    attempt_number: int,
    hints_used: int,
    is_rated: bool,
    puzzle: Puzzle | None = None,
) -> ResolutionSyncDTO:
    normalized_outcome = (
        outcome_kind if outcome_kind in VALID_OUTCOMES else UserPuzzleProgress.Outcome.REVEALED
    )
    clamped_attempt = _clamp(int(attempt_number or 0), 0, MAX_ATTEMPTS)
    clamped_hints = _clamp(int(hints_used or 0), 0, DEFAULT_HINT_COUNT)

    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user_id)
        active_puzzle = (
            puzzle
            if puzzle is not None
            else Puzzle.objects.select_related("source_problem").get(pk=puzzle_id)
        )

        existing = UserPuzzleProgress.objects.filter(user=user, puzzle=active_puzzle).first()
        if existing is not None:
            return ResolutionSyncDTO(
                elo_delta=0,
                new_rating=user.elo_rating,
                total_solved=user.total_solved,
                already_recorded=True,
            )

        clamped_delta = 0
        update_fields: list[str] = []

        if normalized_outcome == UserPuzzleProgress.Outcome.SOLVED:
            user.total_solved = user.total_solved + 1
            update_fields.append("total_solved")

        if is_rated:
            raw_delta = compute_elo_delta(
                user.elo_rating,
                active_puzzle.source_problem.normalized_difficulty,
                normalized_outcome,
                clamped_attempt,
                clamped_hints,
            )
            prev_rating = user.elo_rating
            next_rating = _clamp(prev_rating + raw_delta, DEFAULT_RATING, MAX_ELO_RATING)
            clamped_delta = next_rating - prev_rating
            if next_rating != prev_rating:
                user.elo_rating = next_rating
                update_fields.append("elo_rating")

        updated_seen = _append_seen_source(user.seen_source_ids, active_puzzle.source_problem_id)
        if updated_seen != (user.seen_source_ids or []):
            user.seen_source_ids = updated_seen
            update_fields.append("seen_source_ids")

        UserPuzzleProgress.objects.create(
            user=user,
            puzzle=active_puzzle,
            outcome_kind=normalized_outcome,
            attempt_number=clamped_attempt,
            hints_used=clamped_hints,
            is_rated=is_rated,
            elo_delta=clamped_delta,
            reported=False,
        )

        if update_fields:
            user.save(update_fields=update_fields)

        return ResolutionSyncDTO(
            elo_delta=clamped_delta,
            new_rating=user.elo_rating,
            total_solved=user.total_solved,
            already_recorded=False,
        )


def refund_reported_puzzle_elo(user_id: int, puzzle_id: str) -> int | None:
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user_id)
        progress = (
            UserPuzzleProgress.objects.select_for_update()
            .filter(user=user, puzzle_id=puzzle_id)
            .first()
        )
        if progress is None or progress.reported:
            return None

        progress.reported = True
        if progress.is_rated and progress.elo_delta < 0:
            user.elo_rating = _clamp(
                user.elo_rating - progress.elo_delta,
                DEFAULT_RATING,
                MAX_ELO_RATING,
            )
            progress.elo_delta = 0
            progress.save(update_fields=["reported", "elo_delta"])
            user.save(update_fields=["elo_rating"])
            return user.elo_rating

        progress.save(update_fields=["reported"])
        return None


def outcome_label_for(outcome_kind: str, attempt_number: int) -> str:
    if outcome_kind == UserPuzzleProgress.Outcome.SOLVED:
        tries = attempt_number or 1
        return f"Solved in {tries} attempt" + ("" if tries == 1 else "s")
    if outcome_kind == UserPuzzleProgress.Outcome.FAILED:
        return "Round complete — solution revealed"
    return "Solution Revealed"


def get_user_puzzle_restore_data(user_id: int, puzzle_id: str) -> dict[str, Any] | None:
    progress = (
        UserPuzzleProgress.objects.select_related("puzzle__source_problem")
        .filter(user_id=user_id, puzzle_id=puzzle_id)
        .first()
    )
    if progress is None:
        return None

    puzzle = progress.puzzle
    resolution: ResolutionDTO = _to_resolution_dto(puzzle)
    cached_hints = list(puzzle.hints or [])[: progress.hints_used]
    return {
        "outcome_kind": progress.outcome_kind,
        "outcome_label": outcome_label_for(progress.outcome_kind, progress.attempt_number),
        "attempt_number": progress.attempt_number,
        "hints_used": progress.hints_used,
        "hints": cached_hints,
        "is_rated": progress.is_rated,
        "elo_delta": progress.elo_delta,
        "reported": progress.reported,
        "resolution": resolution,
    }


def get_user_pack_progress(user_id: int, puzzle_ids: list[str]) -> dict[str, dict[str, Any]]:
    if not puzzle_ids:
        return {}
    rows = UserPuzzleProgress.objects.filter(
        user_id=user_id,
        puzzle_id__in=puzzle_ids,
    ).only("puzzle_id", "outcome_kind", "attempt_number")
    return {
        row.puzzle_id: {
            "outcomeKind": row.outcome_kind,
            "attemptNumber": row.attempt_number or MAX_ATTEMPTS,
        }
        for row in rows
    }


def get_user_recent_history(user_id: int, limit: int = 30) -> list[dict[str, Any]]:
    rows = (
        UserPuzzleProgress.objects.select_related("puzzle__source_problem")
        .filter(user_id=user_id)
        .order_by("-updated_at")[:limit]
    )
    items: list[dict[str, Any]] = []
    for row in rows:
        src = row.puzzle.source_problem
        if row.outcome_kind == UserPuzzleProgress.Outcome.SOLVED:
            status_text = f"Solved ({row.attempt_number or 1}t)"
        elif row.outcome_kind == UserPuzzleProgress.Outcome.REVEALED:
            status_text = "Revealed"
        else:
            status_text = "3/3 Used"
        items.append(
            {
                "puzzle_id": row.puzzle_id,
                "platform_label": src.platform_badge,
                "title": src.title,
                "outcome_kind": row.outcome_kind,
                "status_text": status_text,
                "is_rated": row.is_rated,
                "elo_delta": row.elo_delta,
            }
        )
    return items


def reset_user_rating(user_id: int) -> int:
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user_id)
        user.elo_rating = DEFAULT_RATING
        user.save(update_fields=["elo_rating"])
        return user.elo_rating


def clear_user_seen_sources(user_id: int) -> None:
    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user_id)
        user.seen_source_ids = []
        user.save(update_fields=["seen_source_ids"])


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError, OverflowError):
        return default


def import_local_progress(user_id: int, payload: Any) -> dict[str, Any]:
    if not isinstance(payload, dict):
        raise ValueError("Invalid local progress payload.")

    raw_seen = payload.get("seenSourceIds")
    seen_candidates: list[int] = []
    if isinstance(raw_seen, list):
        for item in raw_seen[-MAX_SEEN_SOURCE_IDS:]:
            num = _safe_int(item, 0)
            if num > 0:
                seen_candidates.append(num)

    raw_history = payload.get("puzzleHistory")
    parsed_entries: dict[str, dict[str, Any]] = {}
    if isinstance(raw_history, dict):
        for idx, (pid, entry) in enumerate(raw_history.items()):
            if idx >= MAX_IMPORT_HISTORY_ENTRIES:
                break
            if not isinstance(pid, str) or not pid.strip() or len(pid) > 16:
                continue
            if not isinstance(entry, dict):
                continue
            outcome = entry.get("outcomeKind")
            if outcome not in VALID_OUTCOMES:
                continue
            raw_hints = entry.get("hints")
            if isinstance(raw_hints, list):
                hints_used = _clamp(len(raw_hints), 0, DEFAULT_HINT_COUNT)
            else:
                hints_used = _clamp(_safe_int(entry.get("hintsUsed"), 0), 0, DEFAULT_HINT_COUNT)
            parsed_entries[pid.strip()] = {
                "outcome_kind": outcome,
                "attempt_number": _clamp(_safe_int(entry.get("attemptNumber"), 0), 0, MAX_ATTEMPTS),
                "hints_used": hints_used,
                "is_rated": bool(entry.get("isRated", False)),
                "elo_delta": _clamp(_safe_int(entry.get("eloDelta"), 0), -100, 100),
                "reported": bool(entry.get("reported", False)),
            }

    with transaction.atomic():
        user = User.objects.select_for_update().get(pk=user_id)
        had_existing_progress = UserPuzzleProgress.objects.filter(user=user).exists()
        is_fresh_account = (
            not had_existing_progress
            and user.elo_rating == DEFAULT_RATING
            and user.total_solved == 0
        )

        valid_puzzle_ids = set(
            Puzzle.objects.filter(pk__in=parsed_entries.keys()).values_list("pk", flat=True)
        )
        already_recorded_ids = set(
            UserPuzzleProgress.objects.filter(
                user=user,
                puzzle_id__in=valid_puzzle_ids,
            ).values_list("puzzle_id", flat=True)
        )

        to_create: list[UserPuzzleProgress] = []
        newly_solved = 0
        for pid in valid_puzzle_ids - already_recorded_ids:
            entry = parsed_entries[pid]
            if entry["outcome_kind"] == UserPuzzleProgress.Outcome.SOLVED:
                newly_solved += 1
            to_create.append(
                UserPuzzleProgress(
                    user=user,
                    puzzle_id=pid,
                    outcome_kind=entry["outcome_kind"],
                    attempt_number=entry["attempt_number"],
                    hints_used=entry["hints_used"],
                    is_rated=entry["is_rated"] if is_fresh_account else False,
                    elo_delta=entry["elo_delta"] if is_fresh_account else 0,
                    reported=True,
                )
            )
        if to_create:
            UserPuzzleProgress.objects.bulk_create(to_create, ignore_conflicts=True)

        merged_seen = list(user.seen_source_ids or [])
        for src_id in seen_candidates:
            merged_seen = _append_seen_source(merged_seen, src_id)

        update_fields: list[str] = []
        if merged_seen != (user.seen_source_ids or []):
            user.seen_source_ids = merged_seen
            update_fields.append("seen_source_ids")

        if is_fresh_account:
            imported_rating = _clamp(
                _safe_int(payload.get("rating"), DEFAULT_RATING),
                DEFAULT_RATING,
                MAX_IMPORT_ELO,
            )
            imported_solved = _clamp(
                max(_safe_int(payload.get("totalSolved"), 0), newly_solved),
                0,
                MAX_IMPORT_SOLVED,
            )
            if imported_rating != user.elo_rating:
                user.elo_rating = imported_rating
                update_fields.append("elo_rating")
            if imported_solved != user.total_solved:
                user.total_solved = imported_solved
                update_fields.append("total_solved")
        elif newly_solved > 0:
            user.total_solved = min(MAX_IMPORT_SOLVED, user.total_solved + newly_solved)
            update_fields.append("total_solved")

        if update_fields:
            user.save(update_fields=update_fields)

        return {
            "ok": True,
            "imported_puzzles": len(to_create),
            "elo_rating": user.elo_rating,
            "total_solved": user.total_solved,
        }
