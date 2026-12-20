from __future__ import annotations

import json
import random
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from django.db.models import Exists, OuterRef, QuerySet

from trainer.config import (
    ALLOWED_TOPICS_SET,
    CURRENT_PROMPT_VERSION,
    DEFAULT_RATING,
    DIFFICULTY_BANDS,
    RATED_WINDOW_FALLBACK_ABOVE,
    RATED_WINDOW_FALLBACK_BELOW,
    RATED_WINDOW_PRIMARY_ABOVE,
    RATED_WINDOW_PRIMARY_BELOW,
)
from trainer.models import Puzzle, SourceProblem

PlatformChoice = Literal["both", "codeforces", "atcoder"]
BandChoice = Literal["rated", "all", "warmup", "club_core", "contest_solid", "hard", "custom"]

_IMAGE_PATTERNS = re.compile(
    r"(<img\b|<image\b|\\includegraphics\b|!\[[^\]]*\]\([^)]+\)|see the (?:picture|figure|diagram|image))",
    re.IGNORECASE,
)
_INTERACTIVE_PATTERNS = re.compile(
    r"(this is an interactive problem|interactive task|flush the output|fflush\(stdout\))",
    re.IGNORECASE,
)

STARTER_DATA_PATH = Path(__file__).resolve().parent / "data" / "starter_problems.json"


class NoEligibleProblemError(Exception):
    def __init__(
        self,
        reason: Literal["empty_atcoder_topic", "exhausted", "no_match", "insufficient"],
        message: str,
    ) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class ProblemFilter:
    platform: PlatformChoice = "both"
    band: BandChoice = "rated"
    player_rating: int | None = None
    min_rating: int | None = None
    max_rating: int | None = None
    topic: str | None = None
    topics: tuple[str, ...] = ()
    exclude_source_ids: set[int] = field(default_factory=set)

    @property
    def effective_topics(self) -> tuple[str, ...]:
        raw: list[str] = []
        if self.topic:
            raw.append(self.topic)
        raw.extend(self.topics)
        seen: set[str] = set()
        out: list[str] = []
        for item in raw:
            normalized = " ".join(str(item).strip().lower().split())
            if not normalized or normalized == "random" or normalized in seen:
                continue
            seen.add(normalized)
            out.append(normalized)
        return tuple(out)


def normalize_atcoder_difficulty(raw_difficulty: int) -> int:
    """Calibrate Kenkoooo AtCoder difficulty onto a CF-equivalent numeric scale (>= 800)."""
    if raw_difficulty <= 0:
        return 800
    if raw_difficulty <= 400:
        # Map 0..400 -> 800..1050 (beginner ABCs land cleanly in Warm-up)
        return round(800 + (raw_difficulty / 400) * 250)
    if raw_difficulty <= 1600:
        # Map 400..1600 -> 1050..1900 (AtCoder 800 -> ~1333, 1200 -> ~1617)
        return round(1050 + ((raw_difficulty - 400) / 1200) * 850)
    return max(800, round(raw_difficulty + 300))


def cf_to_atcoder_difficulty(cf_rating: int) -> int:
    """Convert a CF-scale rating into its equivalent Kenkoooo AtCoder raw difficulty."""
    if cf_rating <= 800:
        return 0
    if cf_rating <= 1050:
        # Inverse of 800 + (raw / 400) * 250 (CF 800..1050 -> AtCoder 0..400)
        return round(((cf_rating - 800) / 250) * 400)
    if cf_rating <= 1900:
        # Inverse of 1050 + ((raw - 400) / 1200) * 850 (CF 1050..1900 -> AtCoder 400..1600)
        return round(400 + ((cf_rating - 1050) / 850) * 1200)
    return cf_rating - 300


def normalize_topics(raw_topics: list[str] | None) -> list[str]:
    if not raw_topics:
        return []
    cleaned = {
        " ".join(str(tag).strip().lower().split())
        for tag in raw_topics
        if str(tag).strip()
    }
    return sorted(tag for tag in cleaned if tag in ALLOWED_TOPICS_SET)


def is_text_only_problem(statement: str, tags: list[str] | None = None) -> bool:
    if not statement or not statement.strip():
        return False
    lowered_tags = {str(t).strip().lower() for t in (tags or [])}
    if "interactive" in lowered_tags:
        return False
    if _IMAGE_PATTERNS.search(statement):
        return False
    if _INTERACTIVE_PATTERNS.search(statement):
        return False
    return True


def _base_eligible_queryset(prompt_version: str) -> QuerySet[SourceProblem]:
    flagged_subquery = Puzzle.objects.filter(
        source_problem=OuterRef("pk"),
        prompt_version=prompt_version,
        is_flagged=True,
    )
    unflagged_subquery = Puzzle.objects.filter(
        source_problem=OuterRef("pk"),
        prompt_version=prompt_version,
        is_flagged=False,
    )
    return (
        SourceProblem.objects.filter(is_eligible=True)
        .annotate(
            _has_flagged=Exists(flagged_subquery),
            _has_unflagged=Exists(unflagged_subquery),
        )
        .exclude(_has_flagged=True, _has_unflagged=False)
    )


def _apply_platform_filter(
    qs: QuerySet[SourceProblem], platform: PlatformChoice
) -> QuerySet[SourceProblem]:
    if platform == "codeforces":
        return qs.filter(platform=SourceProblem.Platform.CODEFORCES)
    if platform == "atcoder":
        return qs.filter(platform=SourceProblem.Platform.ATCODER)
    return qs


def _filter_by_topics(
    candidates: list[tuple[int, list[str]]], topics: tuple[str, ...]
) -> list[int]:
    if not topics:
        return [pk for pk, _ in candidates]
    wanted = set(topics)
    return [pk for pk, prob_topics in candidates if wanted.intersection(prob_topics or ())]


def _pick_from_qs(
    qs: QuerySet[SourceProblem],
    *,
    topics: tuple[str, ...],
    exclude_source_ids: set[int],
    rng: random.Random,
) -> tuple[int | None, bool]:
    """Return (picked_id, had_matching_before_exclusions)."""
    if not topics:
        matching_ids = list(qs.values_list("id", flat=True))
    else:
        all_rows = list(qs.values_list("id", "topics"))
        matching_ids = _filter_by_topics(all_rows, topics)
    if not matching_ids:
        return None, False
    unseen_ids = [pk for pk in matching_ids if pk not in exclude_source_ids]
    if not unseen_ids:
        return None, True
    return rng.choice(unseen_ids), True


def _apply_practice_band_filter(
    qs: QuerySet[SourceProblem], filters: ProblemFilter
) -> QuerySet[SourceProblem]:
    if filters.band in DIFFICULTY_BANDS:
        low, high = DIFFICULTY_BANDS[filters.band]
        return qs.filter(
            normalized_difficulty__gte=low,
            normalized_difficulty__lte=high,
        )
    if filters.band == "custom":
        if filters.platform == "atcoder":
            if filters.min_rating is not None:
                if filters.min_rating > 800:
                    qs = qs.filter(
                        raw_difficulty__gte=cf_to_atcoder_difficulty(filters.min_rating)
                    )
                else:
                    # CF <= 800 includes beginner AtCoder problems with raw_difficulty <= 0
                    qs = qs.filter(raw_difficulty__isnull=False)
            if filters.max_rating is not None:
                qs = qs.filter(
                    raw_difficulty__lte=cf_to_atcoder_difficulty(filters.max_rating)
                )
        else:
            if filters.min_rating is not None:
                qs = qs.filter(normalized_difficulty__gte=filters.min_rating)
            if filters.max_rating is not None:
                qs = qs.filter(normalized_difficulty__lte=filters.max_rating)
    return qs


def _eligible_practice_ids(
    filters: ProblemFilter,
    *,
    prompt_version: str,
) -> tuple[list[int], bool, tuple[str, ...]]:
    """Return (unseen_matching_ids, had_any_match_before_exclusions, normalized_topics)."""
    base_qs = _apply_platform_filter(_base_eligible_queryset(prompt_version), filters.platform)
    filtered_qs = _apply_practice_band_filter(base_qs, filters)
    topics = filters.effective_topics

    if not topics:
        matching_ids = list(filtered_qs.values_list("id", flat=True))
    else:
        all_rows = list(filtered_qs.values_list("id", "topics"))
        matching_ids = _filter_by_topics(all_rows, topics)
    if not matching_ids:
        return [], False, topics
    unseen_ids = [pk for pk in matching_ids if pk not in filters.exclude_source_ids]
    return unseen_ids, True, topics


def _raise_empty_practice_error(
    filters: ProblemFilter, *, had_match: bool, topics: tuple[str, ...]
) -> None:
    if had_match:
        raise NoEligibleProblemError(
            "exhausted",
            "You've already seen every problem matching these filters! Try widening the range or resetting history.",
        )
    if filters.platform == "atcoder" and topics:
        if len(topics) == 1:
            msg = (
                f"No AtCoder problems are tagged '{topics[0]}' yet. AtCoder topics populate "
                "automatically as puzzles are solved or revealed, or switch platform to Both/Codeforces."
            )
        else:
            quoted = ", ".join(f"'{t}'" for t in topics)
            msg = (
                f"No AtCoder problems are tagged with any of {quoted} yet. AtCoder topics populate "
                "automatically as puzzles are solved or revealed, or switch platform to Both/Codeforces."
            )
        raise NoEligibleProblemError("empty_atcoder_topic", msg)
    raise NoEligibleProblemError(
        "no_match",
        "No problems match those exact filters. Try a wider rating range or different topics.",
    )


def draw_random_source_problem(
    filters: ProblemFilter,
    *,
    prompt_version: str = CURRENT_PROMPT_VERSION,
    rng: random.Random | None = None,
) -> SourceProblem:
    chooser = rng or random.Random()
    if filters.band == "rated":
        base_qs = _apply_platform_filter(_base_eligible_queryset(prompt_version), filters.platform)
        rating = filters.player_rating if filters.player_rating is not None else DEFAULT_RATING
        windows = (
            (max(800, rating - RATED_WINDOW_PRIMARY_BELOW), rating + RATED_WINDOW_PRIMARY_ABOVE),
            (max(800, rating - RATED_WINDOW_FALLBACK_BELOW), rating + RATED_WINDOW_FALLBACK_ABOVE),
            None,
        )
        saw_any_match = False
        for window in windows:
            window_qs = base_qs
            if window is not None:
                window_qs = window_qs.filter(
                    normalized_difficulty__gte=window[0],
                    normalized_difficulty__lte=window[1],
                )
            picked_id, had_match = _pick_from_qs(
                window_qs,
                topics=(),  # Rated mode always ignores topic filters
                exclude_source_ids=filters.exclude_source_ids,
                rng=chooser,
            )
            saw_any_match = saw_any_match or had_match
            if picked_id is not None:
                return SourceProblem.objects.get(pk=picked_id)
        if saw_any_match:
            raise NoEligibleProblemError(
                "exhausted",
                "You've already seen every eligible puzzle in this pool!",
            )
        raise NoEligibleProblemError(
            "no_match",
            "No eligible problems are available yet. Run seed_starter or ingest.",
        )

    unseen_ids, had_match, topics = _eligible_practice_ids(
        filters, prompt_version=prompt_version
    )
    if unseen_ids:
        return SourceProblem.objects.get(pk=chooser.choice(unseen_ids))

    _raise_empty_practice_error(filters, had_match=had_match, topics=topics)
    raise AssertionError("unreachable")


def draw_random_source_problems(
    filters: ProblemFilter,
    count: int,
    *,
    prompt_version: str = CURRENT_PROMPT_VERSION,
    rng: random.Random | None = None,
) -> list[SourceProblem]:
    if count < 1:
        raise ValueError("count must be at least 1.")
    chooser = rng or random.Random()
    unseen_ids, had_match, topics = _eligible_practice_ids(
        filters, prompt_version=prompt_version
    )
    if not unseen_ids:
        _raise_empty_practice_error(filters, had_match=had_match, topics=topics)
    if len(unseen_ids) < count:
        noun = "puzzle" if len(unseen_ids) == 1 else "puzzles"
        raise NoEligibleProblemError(
            "insufficient",
            f"Only {len(unseen_ids)} matching {noun} available for these filters (need {count}). "
            "Try widening the rating range, choosing more topics, or lowering the pack size.",
        )
    picked_ids = chooser.sample(unseen_ids, count)
    by_id = SourceProblem.objects.in_bulk(picked_ids)
    return [by_id[pk] for pk in picked_ids]


def seed_starter_problems(data_path: Path = STARTER_DATA_PATH) -> int:
    rows = json.loads(data_path.read_text(encoding="utf-8"))
    created_count = 0
    for row in rows:
        platform = row["platform"]
        raw_diff = row.get("raw_difficulty")
        norm_diff = (
            normalize_atcoder_difficulty(raw_diff)
            if platform == SourceProblem.Platform.ATCODER and raw_diff is not None
            else int(row["normalized_difficulty"])
        )
        problem, created = SourceProblem.objects.get_or_create(
            external_id=row["external_id"],
            defaults={
                "platform": platform,
                "title": row["title"],
                "url": row["url"],
                "statement": row["statement"],
                "constraints_text": row.get("constraints_text", ""),
                "sample_tests": row.get("sample_tests", []),
                "sample_note": row.get("sample_note", ""),
                "reference_solution": row["reference_solution"],
                "raw_difficulty": raw_diff,
                "normalized_difficulty": norm_diff,
                "topics": normalize_topics(row.get("topics")),
                "is_eligible": is_text_only_problem(row["statement"], row.get("topics")),
            },
        )
        if created:
            created_count += 1
        elif not problem.sample_tests and row.get("sample_tests"):
            problem.sample_tests = row["sample_tests"]
            if not problem.sample_note and row.get("sample_note"):
                problem.sample_note = row["sample_note"]
            problem.save(update_fields=["sample_tests", "sample_note"])
    return created_count


def import_topics_map(mapping: dict[str, list[str]]) -> int:
    updated_count = 0
    for external_id, raw_tags in mapping.items():
        cleaned = normalize_topics(raw_tags)
        if not cleaned:
            continue
        problem = SourceProblem.objects.filter(external_id=external_id).first()
        if problem is None:
            continue
        merged = sorted(set(problem.topics or []) | set(cleaned))
        if merged != (problem.topics or []):
            problem.topics = merged
            problem.save(update_fields=["topics"])
            updated_count += 1
    return updated_count
