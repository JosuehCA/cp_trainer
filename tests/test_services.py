from __future__ import annotations

import dataclasses
import random

import pytest
from django.utils import timezone

from trainer.ai.provider import FakeLLMProvider
from trainer.ai.schemas import CoachReplySchema, CoachReplyWithTakeawaySchema, HintsSchema, TakeawaySchema
from trainer.models import DailyAIUsage, Pack, Puzzle, PuzzleReport, SourceProblem
from trainer.problem_bank import ProblemFilter
from trainer.services import (
    DailyBudgetExceededError,
    PublicPuzzleDTO,
    draw_puzzle,
    get_hint,
    get_pack_view,
    get_public_puzzle,
    has_cached_hint,
    has_cached_takeaway,
    preview_pack,
    publish_pack,
    report_puzzle,
    reveal_puzzle,
    submit_attempt,
    swap_pack_slot,
)


def test_draw_puzzle_makes_zero_ai_calls_and_memoizes_by_source_problem(
    db, make_source_problem, settings
):
    settings.DAILY_AI_BUDGET = 0  # Drawing must work even with 0 AI budget!
    make_source_problem(
        external_id="ac:abc250_d",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=650,
        normalized_difficulty=1227,
        topics=[],
    )
    filters = ProblemFilter(platform="atcoder", band="all")

    dto1, cache_hit1 = draw_puzzle(filters, rng=random.Random(1))
    assert cache_hit1 is False
    assert dto1.is_rated is False
    assert dto1.hint_count == 2
    assert DailyAIUsage.objects.count() == 0

    puzzle = Puzzle.objects.get(pk=dto1.id)
    assert puzzle.hints == []
    assert puzzle.takeaway == ""
    assert has_cached_hint(dto1.id, 1) is False
    assert has_cached_takeaway(dto1.id) is False

    # Second draw on same SourceProblem hits memoized Puzzle row
    dto2, cache_hit2 = draw_puzzle(filters, rng=random.Random(1))
    assert cache_hit2 is True
    assert dto2.id == dto1.id
    assert DailyAIUsage.objects.count() == 0


def test_draw_puzzle_sets_is_rated_only_for_rated_band(db, make_source_problem):
    make_source_problem(external_id="cf:850A", raw_difficulty=850, normalized_difficulty=850)
    rated_dto, _ = draw_puzzle(ProblemFilter(platform="both", band="rated", player_rating=800))
    practice_dto, _ = draw_puzzle(ProblemFilter(platform="both", band="warmup"))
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
    dto, _ = draw_puzzle(ProblemFilter(platform="both", band="all"))
    assert len(provider.calls) == 0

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

    # Turn 1 Submit makes exactly ONE single LLM call (medium effort), never two!
    turn1 = submit_attempt(
        dto.id,
        history=[],
        user_answer="Try all pairs with nested loops",
        attempt_number=1,
        provider=provider,
    )
    assert len(provider.calls) == 1
    assert provider.calls[0][0] is CoachReplyWithTakeawaySchema
    assert provider.calls[0][2] == "medium"
    assert turn1.is_finished is False
    assert turn1.resolution is None
    assert turn1.status == "partial"
    assert has_cached_takeaway(dto.id) is False

    turn2 = submit_attempt(
        dto.id,
        history=[{"user": "Try all pairs", "coach": turn1.feedback}],
        user_answer="Still checking pairs",
        attempt_number=2,
        provider=provider,
    )
    assert len(provider.calls) == 2
    assert turn2.is_finished is False
    assert turn2.resolution is None


def test_submit_attempt_single_call_lazy_solve_and_attempt_3_cache_takeaway_and_backfill_atcoder(
    db, make_source_problem
):
    ac = make_source_problem(
        external_id="ac:abc310_d",
        platform=SourceProblem.Platform.ATCODER,
        url="https://atcoder.jp/contests/abc310/tasks/abc310_d",
        raw_difficulty=900,
        normalized_difficulty=1400,
        topics=[],
    )
    provider_solve = FakeLLMProvider(
        coach_factory=lambda _: CoachReplySchema(
            status="solved", feedback="Spot on!", missed_aspect="none"
        )
    )
    dto, _ = draw_puzzle(ProblemFilter(platform="atcoder", band="all"))
    assert len(provider_solve.calls) == 0

    # Turn 1 solve on uncached puzzle = ONE single LLM call, caches takeaway + backfills AtCoder topics
    res_solved = submit_attempt(
        dto.id,
        history=[],
        user_answer="dp[i] = max(dp[i-1], dp[i-2] + a[i-1])",
        attempt_number=1,
        provider=provider_solve,
    )
    assert len(provider_solve.calls) == 1
    assert res_solved.is_finished is True
    assert res_solved.resolution is not None
    assert not hasattr(res_solved.resolution, "completed_cpp")
    assert "dp[i-2]" in res_solved.resolution.takeaway
    assert res_solved.resolution.original_url == ac.url
    assert res_solved.resolution.topics == ["dp"]

    ac.refresh_from_db()
    assert ac.topics == ["dp"]
    assert has_cached_takeaway(dto.id) is True

    # Subsequent reveal on same puzzle uses cached DB takeaway with 0 AI calls!
    cached_rev = reveal_puzzle(dto.id)
    assert "dp[i-2]" in cached_rev.takeaway
    assert len(provider_solve.calls) == 1

    # Attempt 3 miss on a brand-new uncached puzzle also resolves & caches in 1 single LLM call
    src2 = make_source_problem(external_id="cf:1500B", url="https://codeforces.com/problemset/problem/1500/B")
    dto2, _ = draw_puzzle(ProblemFilter(platform="codeforces", band="all"))
    provider_miss = FakeLLMProvider(
        coach_factory=lambda _: CoachReplySchema(
            status="incorrect", feedback="Good try! Let's check the solution.", missed_aspect="logic"
        )
    )
    res_final = submit_attempt(
        dto2.id,
        history=[],
        user_answer="Random guess",
        attempt_number=3,
        provider=provider_miss,
    )
    assert len(provider_miss.calls) == 1
    assert res_final.is_finished is True
    assert res_final.resolution is not None
    assert res_final.resolution.original_url == src2.url
    assert has_cached_takeaway(dto2.id) is True

    # Subsequent coaching turn on already-cached puzzle uses plain CoachReplySchema
    submit_attempt(
        dto2.id,
        history=[],
        user_answer="Another try",
        attempt_number=1,
        provider=provider_miss,
    )
    assert provider_miss.calls[-1][0] is CoachReplySchema

    with pytest.raises(ValueError):
        submit_attempt(dto2.id, history=[], user_answer="x", attempt_number=4, provider=provider_miss)


def test_lazy_hints_generate_once_on_first_tap_then_serve_from_cache(
    db, make_source_problem, settings
):
    make_source_problem(external_id="cf:1400C")
    provider = FakeLLMProvider()
    dto, _ = draw_puzzle(ProblemFilter(platform="both", band="all"))
    assert len(provider.calls) == 0

    # First hint tap generates & caches BOTH hints in 1 low-effort AI call
    h1 = get_hint(dto.id, 1, provider=provider)
    assert h1
    assert len(provider.calls) == 1
    assert provider.calls[0][0] is HintsSchema
    assert provider.calls[0][2] == "low"
    usage = DailyAIUsage.objects.get(date=timezone.localdate())
    assert usage.generation_calls == 1
    assert usage.coaching_calls == 0

    # Hint 2 and repeat Hint 1 serve from DB with 0 AI calls, even at 0 daily budget!
    settings.DAILY_AI_BUDGET = 0
    h2 = get_hint(dto.id, 2)
    h1_again = get_hint(dto.id, 1)
    assert h2 and h1 != h2
    assert h1_again == h1
    assert len(provider.calls) == 1
    usage.refresh_from_db()
    assert usage.generation_calls == 1

    with pytest.raises(ValueError):
        get_hint(dto.id, 3)


def test_lazy_reveal_generates_once_backfills_atcoder_then_serves_from_cache(
    db, make_source_problem, settings
):
    ac = make_source_problem(
        external_id="ac:abc280_d",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=700,
        normalized_difficulty=1260,
        topics=[],
    )
    provider = FakeLLMProvider()
    dto, _ = draw_puzzle(ProblemFilter(platform="atcoder", band="all"))
    assert len(provider.calls) == 0

    # First reveal generates & caches takeaway + backfills AtCoder topics in 1 low-effort call
    res1 = reveal_puzzle(dto.id, provider=provider)
    assert "dp[i-2]" in res1.takeaway
    assert res1.topics == ["dp"]
    assert len(provider.calls) == 1
    assert provider.calls[0][0] is TakeawaySchema
    assert provider.calls[0][2] == "low"

    ac.refresh_from_db()
    assert ac.topics == ["dp"]

    # Subsequent reveal serves from DB with 0 AI calls even with 0 daily budget & provider=None
    settings.DAILY_AI_BUDGET = 0
    res2 = reveal_puzzle(dto.id)
    assert res2.takeaway == res1.takeaway
    assert len(provider.calls) == 1


def test_report_puzzle_flags_puzzle_and_excludes_it_from_future_draws(db, make_source_problem):
    src1 = make_source_problem(external_id="cf:1400D")
    src2 = make_source_problem(external_id="cf:1400E")
    dto, _ = draw_puzzle(ProblemFilter(platform="both", band="all", exclude_source_ids={src2.id}))
    assert dto.source_problem_id == src1.id

    report_puzzle(dto.id, PuzzleReport.Reason.WRONG_SOLUTION)
    assert PuzzleReport.objects.filter(puzzle_id=dto.id).count() == 1
    assert Puzzle.objects.get(pk=dto.id).is_flagged is True

    # Future draw skips the flagged source and picks src2
    dto2, _ = draw_puzzle(ProblemFilter(platform="both", band="all"))
    assert dto2.source_problem_id == src2.id


def test_daily_budget_blocks_new_ai_calls_but_allows_draw_and_cached_hint_reveal(
    db, make_source_problem, settings
):
    settings.DAILY_AI_BUDGET = 1
    src = make_source_problem(external_id="cf:1400F")
    make_source_problem(external_id="cf:1400G")
    provider = FakeLLMProvider()

    # Drawing makes 0 AI calls -> budget untouched
    dto, _ = draw_puzzle(ProblemFilter(platform="both", band="all", exclude_source_ids={src.id}))
    assert DailyAIUsage.objects.count() == 0

    # First Hint 1 uses the 1 allowed AI call
    assert get_hint(dto.id, 1, provider=provider)

    # Cached Hint 2 still works even at daily budget cap
    assert get_hint(dto.id, 2, provider=provider)

    # Drawing another brand-new puzzle STILL works at daily budget cap (0 AI calls!)
    dto2, _ = draw_puzzle(ProblemFilter(platform="both", band="all", exclude_source_ids={dto.source_problem_id}))
    assert dto2.id != dto.id

    # Uncached Reveal or Submit hits the daily budget cap
    with pytest.raises(DailyBudgetExceededError):
        reveal_puzzle(dto.id, provider=provider)
    with pytest.raises(DailyBudgetExceededError):
        submit_attempt(dto.id, history=[], user_answer="dp", attempt_number=1, provider=provider)


def test_publish_pack_is_immutable_and_validates_count_2_to_8(db, make_source_problem):
    for i in range(4):
        make_source_problem(external_id=f"cf:1600{i}", raw_difficulty=1500, normalized_difficulty=1500)

    preview = preview_pack(
        ProblemFilter(platform="both", band="all"),
        count=3,
        blind_mode=True,
    )
    assert len(preview) == 3
    assert len({p.id for p in preview}) == 3

    swapped = swap_pack_slot(
        ProblemFilter(platform="both", band="all"),
        exclude_puzzle_ids=[p.id for p in preview],
        blind_mode=True,
    )
    assert swapped.id not in {p.id for p in preview}

    pack = publish_pack("Tuesday DP Warm-up", [preview[0].id, preview[1].id, swapped.id], blind_mode=True)
    assert isinstance(pack, Pack)

    pack_view = get_pack_view(pack.code)
    assert DailyAIUsage.objects.count() == 0  # 0 AI calls across preview, swap, publish, and load!
    assert pack_view["title"] == "Tuesday DP Warm-up"
    assert pack_view["blind_mode"] is True
    assert [p.id for p in pack_view["puzzles"]] == [preview[0].id, preview[1].id, swapped.id]

    with pytest.raises(ValueError):
        publish_pack("Too Small", [preview[0].id])
    with pytest.raises(ValueError):
        preview_pack(ProblemFilter(platform="both", band="all"), count=9, blind_mode=False)


def test_preview_pack_fails_upfront_without_creating_puzzles_when_pool_is_too_small(
    db, make_source_problem
):
    from trainer.problem_bank import NoEligibleProblemError

    make_source_problem(external_id="cf:1500P1", raw_difficulty=1500, normalized_difficulty=1500, topics=["dp"])
    make_source_problem(external_id="cf:1500P2", raw_difficulty=1500, normalized_difficulty=1500, topics=["dp"])

    with pytest.raises(NoEligibleProblemError) as exc_info:
        preview_pack(
            ProblemFilter(platform="codeforces", band="all", topic="dp"),
            count=4,
            blind_mode=False,
        )
    assert exc_info.value.reason == "insufficient"
    assert "2" in str(exc_info.value) and "4" in str(exc_info.value)
    assert "resetting history" not in str(exc_info.value).lower()
    # Must fail before creating any Puzzle rows!
    assert Puzzle.objects.count() == 0

    with pytest.raises(NoEligibleProblemError) as exc_none:
        preview_pack(
            ProblemFilter(platform="codeforces", band="all", topic="trees"),
            count=2,
            blind_mode=False,
        )
    assert exc_none.value.reason == "no_match"
    assert Puzzle.objects.count() == 0


def test_pack_services_support_multi_topic_or_and_combined_filter_failures(
    db, make_source_problem
):
    from trainer.problem_bank import NoEligibleProblemError

    s_dp_in = make_source_problem(
        external_id="cf:1300T1", raw_difficulty=1300, normalized_difficulty=1300, topics=["dp"]
    )
    s_gr_in = make_source_problem(
        external_id="cf:1400T2", raw_difficulty=1400, normalized_difficulty=1400, topics=["greedy"]
    )
    s_dp_in2 = make_source_problem(
        external_id="cf:1450T3", raw_difficulty=1450, normalized_difficulty=1450, topics=["dp"]
    )
    # Matches topics, outside rating range
    make_source_problem(
        external_id="cf:1900T4", raw_difficulty=1900, normalized_difficulty=1900, topics=["greedy"]
    )
    # Matches rating range, different topic
    make_source_problem(
        external_id="cf:1350T5", raw_difficulty=1350, normalized_difficulty=1350, topics=["graphs"]
    )

    combined = ProblemFilter(
        platform="codeforces",
        band="custom",
        min_rating=1200,
        max_rating=1500,
        topics=("dp", "greedy"),
    )

    # Asking for 4 when only 3 satisfy BOTH rating range and OR topics -> insufficient, 0 Puzzles created
    with pytest.raises(NoEligibleProblemError) as exc_short:
        preview_pack(combined, count=4, blind_mode=False)
    assert exc_short.value.reason == "insufficient"
    assert "3" in str(exc_short.value) and "4" in str(exc_short.value)
    assert Puzzle.objects.count() == 0

    # Asking for 2 succeeds using only the 3 matching source problems
    preview = preview_pack(combined, count=2, blind_mode=False, rng=random.Random(3))
    allowed_ids = {s_dp_in.id, s_gr_in.id, s_dp_in2.id}
    assert {p.source_problem_id for p in preview}.issubset(allowed_ids)

    # Swapping pulls the remaining 3rd matching problem
    replacement = swap_pack_slot(
        combined,
        exclude_puzzle_ids=[p.id for p in preview],
        blind_mode=False,
        rng=random.Random(3),
    )
    assert replacement.source_problem_id in allowed_ids
    assert replacement.source_problem_id not in {p.source_problem_id for p in preview}

    # Swapping once all 3 matching problems are excluded fails with exhausted (pack-appropriate message)
    with pytest.raises(NoEligibleProblemError) as exc_swap:
        swap_pack_slot(
            combined,
            exclude_puzzle_ids=[p.id for p in preview] + [replacement.id],
            blind_mode=False,
        )
    assert exc_swap.value.reason == "exhausted"
    assert "resetting history" not in str(exc_swap.value).lower()
