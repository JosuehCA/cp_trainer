from __future__ import annotations

import dataclasses
import random

import pytest
from django.utils import timezone

from trainer.ai.provider import FakeLLMProvider
from trainer.ai.schemas import CoachReplySchema
from trainer.models import DailyAIUsage, Pack, Puzzle, PuzzleReport, SourceProblem
from trainer.problem_bank import ProblemFilter
from trainer.services import (
    DailyBudgetExceededError,
    PublicPuzzleDTO,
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


def test_draw_puzzle_memoizes_by_source_problem_and_backfills_atcoder_topics(
    db, make_source_problem
):
    ac = make_source_problem(
        external_id="ac:abc250_d",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=650,
        normalized_difficulty=1227,
        topics=[],
    )
    provider = FakeLLMProvider()
    filters = ProblemFilter(platform="atcoder", band="all")

    dto1, cache_hit1 = draw_puzzle(filters, provider=provider, rng=random.Random(1))
    assert cache_hit1 is False
    assert dto1.is_rated is False
    assert len(provider.calls) == 1
    usage = DailyAIUsage.objects.get(date=timezone.localdate())
    assert usage.generation_calls == 1
    assert usage.coaching_calls == 0

    # AtCoder untagged SourceProblem receives lazy topic backfill at zero extra API calls
    ac.refresh_from_db()
    assert ac.topics == ["dp"]

    # Second draw on same SourceProblem hits memoized cache with 0 extra AI calls
    dto2, cache_hit2 = draw_puzzle(filters, provider=provider, rng=random.Random(1))
    assert cache_hit2 is True
    assert dto2.id == dto1.id
    assert len(provider.calls) == 1
    usage.refresh_from_db()
    assert usage.generation_calls == 1


def test_draw_puzzle_sets_is_rated_only_for_rated_band(db, make_source_problem):
    make_source_problem(external_id="cf:850A", raw_difficulty=850, normalized_difficulty=850)
    provider = FakeLLMProvider()
    rated_dto, _ = draw_puzzle(
        ProblemFilter(platform="both", band="rated", player_rating=800),
        provider=provider,
    )
    practice_dto, _ = draw_puzzle(
        ProblemFilter(platform="both", band="warmup"),
        provider=provider,
    )
    assert rated_dto.is_rated is True
    assert practice_dto.is_rated is False


def test_no_solution_or_rubric_leaked_in_public_or_partial_attempt_dtos(db, make_source_problem):
    make_source_problem(external_id="cf:1500A", raw_difficulty=1500, normalized_difficulty=1500)
    provider = FakeLLMProvider(
        coach_factory=lambda _: CoachReplySchema(
            status="partial",
            feedback="Almost—check your complexity when N=2e5.",
            missed_aspect="complexity",
        )
    )
    dto, _ = draw_puzzle(ProblemFilter(platform="both", band="all"), provider=provider)
    public_fields = {f.name for f in dataclasses.fields(PublicPuzzleDTO)}
    assert "completed_cpp" not in public_fields
    assert "cpp_snippet" not in public_fields
    assert "takeaway" not in public_fields
    assert "rubric" not in public_fields

    fetched = get_public_puzzle(dto.id)
    assert fetched.id == dto.id
    assert len(fetched.sample_tests) == 2
    assert fetched.sample_tests[0]["input"] == "3\n2 5 1"
    assert fetched.sample_tests[0]["output"] == "6"
    assert "Sample 1" in str(fetched.sample_note_html)
    assert "There are N cakes" in str(fetched.statement_html)
    assert fetched.time_limit == "2s"

    turn1 = submit_attempt(
        dto.id,
        history=[],
        user_answer="Try all pairs with nested loops",
        attempt_number=1,
        provider=provider,
    )
    assert turn1.is_finished is False
    assert turn1.resolution is None
    assert turn1.status == "partial"

    turn2 = submit_attempt(
        dto.id,
        history=[{"user": "Try all pairs", "coach": turn1.feedback}],
        user_answer="Still checking pairs",
        attempt_number=2,
        provider=provider,
    )
    assert turn2.is_finished is False
    assert turn2.resolution is None


def test_submit_attempt_unlocks_resolution_on_solved_or_attempt_3(db, make_source_problem):
    src = make_source_problem(external_id="cf:1500B", url="https://codeforces.com/problemset/problem/1500/B")
    provider_solve = FakeLLMProvider(
        coach_factory=lambda _: CoachReplySchema(
            status="solved", feedback="Spot on!", missed_aspect="none"
        )
    )
    dto, _ = draw_puzzle(ProblemFilter(platform="both", band="all"), provider=provider_solve)
    res_solved = submit_attempt(
        dto.id,
        history=[],
        user_answer="dp[i] = max(dp[i-1], dp[i-2] + a[i-1])",
        attempt_number=1,
        provider=provider_solve,
    )
    assert res_solved.is_finished is True
    assert res_solved.resolution is not None
    assert not hasattr(res_solved.resolution, "completed_cpp")
    assert "dp[i-2]" in res_solved.resolution.takeaway
    assert res_solved.resolution.original_url == src.url

    provider_miss = FakeLLMProvider(
        coach_factory=lambda _: CoachReplySchema(
            status="incorrect", feedback="Good try! Let's check the solution.", missed_aspect="logic"
        )
    )
    res_final = submit_attempt(
        dto.id,
        history=[],
        user_answer="Random guess",
        attempt_number=3,
        provider=provider_miss,
    )
    assert res_final.is_finished is True
    assert res_final.resolution is not None

    with pytest.raises(ValueError):
        submit_attempt(dto.id, history=[], user_answer="x", attempt_number=4, provider=provider_miss)


def test_hint_and_reveal_make_zero_ai_calls(db, make_source_problem):
    make_source_problem(external_id="cf:1400C")
    provider = FakeLLMProvider()
    dto, _ = draw_puzzle(ProblemFilter(platform="both", band="all"), provider=provider)
    calls_before = len(provider.calls)
    usage_before = DailyAIUsage.objects.get(date=timezone.localdate()).total_calls

    h1 = get_hint(dto.id, 1)
    h2 = get_hint(dto.id, 2)
    resolution = reveal_puzzle(dto.id)

    assert h1 and h2 and h1 != h2
    assert "dp[i-2]" in resolution.takeaway
    assert len(provider.calls) == calls_before
    assert DailyAIUsage.objects.get(date=timezone.localdate()).total_calls == usage_before

    with pytest.raises(ValueError):
        get_hint(dto.id, 3)


def test_report_puzzle_flags_puzzle_and_excludes_it_from_future_draws(db, make_source_problem):
    src1 = make_source_problem(external_id="cf:1400D")
    src2 = make_source_problem(external_id="cf:1400E")
    provider = FakeLLMProvider()
    dto, _ = draw_puzzle(
        ProblemFilter(platform="both", band="all", exclude_source_ids={src2.id}),
        provider=provider,
    )
    assert dto.source_problem_id == src1.id

    report_puzzle(dto.id, PuzzleReport.Reason.WRONG_SOLUTION)
    assert PuzzleReport.objects.filter(puzzle_id=dto.id).count() == 1
    assert Puzzle.objects.get(pk=dto.id).is_flagged is True

    # Future draw skips the flagged source and picks src2
    dto2, _ = draw_puzzle(ProblemFilter(platform="both", band="all"), provider=provider)
    assert dto2.source_problem_id == src2.id


def test_daily_budget_blocks_new_ai_calls_but_allows_cached_hit(db, make_source_problem, settings):
    settings.DAILY_AI_BUDGET = 1
    src = make_source_problem(external_id="cf:1400F")
    provider = FakeLLMProvider()

    # First draw uses the 1 allowed call
    dto, hit = draw_puzzle(ProblemFilter(platform="both", band="all"), provider=provider)
    assert hit is False

    # Same problem is cached -> still served even at budget cap!
    dto2, hit2 = draw_puzzle(ProblemFilter(platform="both", band="all"), provider=provider)
    assert hit2 is True
    assert dto2.id == dto.id

    # A brand-new uncached source problem hits the daily budget cap
    make_source_problem(external_id="cf:1400G")
    with pytest.raises(DailyBudgetExceededError):
        draw_puzzle(
            ProblemFilter(platform="both", band="all", exclude_source_ids={src.id}),
            provider=provider,
        )


def test_publish_pack_is_immutable_and_validates_count_2_to_8(db, make_source_problem):
    for i in range(4):
        make_source_problem(external_id=f"cf:1600{i}", raw_difficulty=1500, normalized_difficulty=1500)
    provider = FakeLLMProvider()

    preview = preview_pack(
        ProblemFilter(platform="both", band="all"),
        count=3,
        blind_mode=True,
        provider=provider,
    )
    assert len(preview) == 3
    assert len({p.id for p in preview}) == 3

    swapped = swap_pack_slot(
        ProblemFilter(platform="both", band="all"),
        exclude_puzzle_ids=[p.id for p in preview],
        blind_mode=True,
        provider=provider,
    )
    assert swapped.id not in {p.id for p in preview}

    pack = publish_pack("Tuesday DP Warm-up", [preview[0].id, preview[1].id, swapped.id], blind_mode=True)
    assert isinstance(pack, Pack)

    calls_before = len(provider.calls)
    pack_view = get_pack_view(pack.code)
    assert len(provider.calls) == calls_before  # 0 AI calls to load a published pack!
    assert pack_view["title"] == "Tuesday DP Warm-up"
    assert pack_view["blind_mode"] is True
    assert [p.id for p in pack_view["puzzles"]] == [preview[0].id, preview[1].id, swapped.id]

    with pytest.raises(ValueError):
        publish_pack("Too Small", [preview[0].id])
    with pytest.raises(ValueError):
        preview_pack(ProblemFilter(platform="both", band="all"), count=9, blind_mode=False, provider=provider)
