from __future__ import annotations

import json
from typing import Any

from django.http import HttpRequest

from trainer.config import DEFAULT_RATING
from trainer.problem_bank import ProblemFilter

VALID_PLATFORMS = {"both", "codeforces", "atcoder"}
VALID_BANDS = {"rated", "all", "warmup", "club_core", "contest_solid", "hard", "custom"}


def parse_int(raw: Any, default: int | None = None) -> int | None:
    if raw is None:
        return default
    text = str(raw).strip()
    if not text:
        return default
    try:
        return int(text)
    except ValueError:
        return default


def parse_bool(raw: Any) -> bool:
    return str(raw or "").strip().lower() in {"1", "true", "on", "yes"}


def parse_exclude_ids(raw: Any) -> set[int]:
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
        parsed = parse_int(item)
        if parsed is not None:
            result.add(parsed)
    return result


def parse_topics_from_post(request: HttpRequest) -> tuple[str, ...]:
    raw_items = [*request.POST.getlist("topics"), *request.POST.getlist("topic")]
    seen: set[str] = set()
    out: list[str] = []
    for item in raw_items:
        normalized = " ".join(str(item).strip().lower().split())
        if not normalized or normalized == "random" or normalized in seen:
            continue
        seen.add(normalized)
        out.append(normalized)
    return tuple(out)


def parse_filter_from_post(
    request: HttpRequest,
    *,
    force_practice: bool = False,
    override_player_rating: int | None = None,
    override_exclude_ids: set[int] | None = None,
) -> tuple[ProblemFilter, bool]:
    mode = "practice" if force_practice else (request.POST.get("mode") or "rated").strip().lower()
    platform = (request.POST.get("platform") or "both").strip().lower()
    if platform not in VALID_PLATFORMS:
        platform = "both"

    blind_mode = parse_bool(request.POST.get("blind_mode"))
    exclude_ids = (
        set(override_exclude_ids)
        if override_exclude_ids is not None
        else parse_exclude_ids(request.POST.get("exclude_source_ids"))
    )

    if mode == "rated":
        player_rating = (
            override_player_rating
            if override_player_rating is not None
            else parse_int(request.POST.get("player_rating"), DEFAULT_RATING)
        )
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
    if band not in VALID_BANDS or band == "rated":
        band = "all"
    min_rating = parse_int(request.POST.get("min_rating"))
    max_rating = parse_int(request.POST.get("max_rating"))
    if min_rating is not None and max_rating is not None and min_rating > max_rating:
        min_rating, max_rating = max_rating, min_rating
    topics = parse_topics_from_post(request)

    return (
        ProblemFilter(
            platform=platform,  # type: ignore[arg-type]
            band=band,  # type: ignore[arg-type]
            min_rating=min_rating,
            max_rating=max_rating,
            topic=topics[0] if len(topics) == 1 else None,
            topics=topics,
            exclude_source_ids=exclude_ids,
        ),
        blind_mode,
    )
