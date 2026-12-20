import random

import pytest

from trainer.config import (
    ALLOWED_TOPICS,
    CURRENT_PROMPT_VERSION,
    DEFAULT_RATING,
    DIFFICULTY_BANDS,
    ELO_K_FACTOR,
    MAX_ATTEMPTS,
)
from trainer.models import DailyAIUsage, Pack, PackPuzzle, Puzzle, PuzzleReport, SourceProblem
from trainer.problem_bank import (
    NoEligibleProblemError,
    ProblemFilter,
    cf_to_atcoder_difficulty,
    draw_random_source_problem,
    import_topics_map,
    is_text_only_problem,
    normalize_atcoder_difficulty,
    seed_starter_problems,
)


def test_config_pins_spec_values():
    assert DEFAULT_RATING == 800
    assert MAX_ATTEMPTS == 3
    assert ELO_K_FACTOR == 32
    assert len(ALLOWED_TOPICS) == 36
    assert "interactive" not in ALLOWED_TOPICS
    assert "two pointers" in ALLOWED_TOPICS
    assert "2-sat" in ALLOWED_TOPICS
    assert DIFFICULTY_BANDS["warmup"] == (800, 1100)
    assert DIFFICULTY_BANDS["club_core"] == (1100, 1500)
    assert DIFFICULTY_BANDS["contest_solid"] == (1500, 1900)
    assert DIFFICULTY_BANDS["hard"] == (1900, 2300)


def test_normalize_atcoder_difficulty_maps_beginner_abc_into_warmup():
    assert 800 <= normalize_atcoder_difficulty(-200) <= 950
    assert 800 <= normalize_atcoder_difficulty(200) <= 1100
    assert 1200 <= normalize_atcoder_difficulty(800) <= 1500
    assert normalize_atcoder_difficulty(1600) >= 1800


def test_cf_to_atcoder_difficulty_inverts_normalization():
    assert cf_to_atcoder_difficulty(800) == 0
    assert cf_to_atcoder_difficulty(1050) == 400
    assert cf_to_atcoder_difficulty(1333) == 800
    assert cf_to_atcoder_difficulty(1617) == 1200
    assert cf_to_atcoder_difficulty(1900) == 1600
    assert cf_to_atcoder_difficulty(2200) == 1900
    for raw in (0, 200, 400, 600, 800, 1200, 1600, 2000):
        cf = normalize_atcoder_difficulty(raw)
        assert abs(cf_to_atcoder_difficulty(cf) - raw) <= 1


def test_is_text_only_problem_rejects_images_and_interactive():
    assert is_text_only_problem("There are N cakes on a table.", ["dp"]) is True
    assert is_text_only_problem("See figure <img src='a.png'>", ["dp"]) is False
    assert is_text_only_problem("See <image> below.", ["dp"]) is False
    assert is_text_only_problem(r"Shown in \includegraphics{g.png}", []) is False
    assert is_text_only_problem("This is an interactive problem.", ["interactive"]) is False
    assert is_text_only_problem("Normal statement.", ["interactive"]) is False


def test_draw_random_source_problem_respects_all_bands_custom_atcoder_raw_and_exclusions(
    db, make_source_problem
):
    cf_dp = make_source_problem(
        external_id="cf:1800A",
        platform=SourceProblem.Platform.CODEFORCES,
        raw_difficulty=1400,
        normalized_difficulty=1400,
        topics=["dp"],
    )
    ac_beginner = make_source_problem(
        external_id="ac:abc300_a",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=-200,
        normalized_difficulty=800,
        topics=[],
    )
    ac_untagged = make_source_problem(
        external_id="ac:abc300_c",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=600,
        normalized_difficulty=normalize_atcoder_difficulty(600),
        topics=[],
    )
    flagged_source = make_source_problem(
        external_id="cf:1800B",
        platform=SourceProblem.Platform.CODEFORCES,
        raw_difficulty=1450,
        normalized_difficulty=1450,
        topics=["dp"],
    )
    Puzzle.objects.create(
        source_problem=flagged_source,
        prompt_version=CURRENT_PROMPT_VERSION,
        brief="Brief",
        focus_prompt="Prompt",
        cpp_snippet="int main() { // TODO - CODE HERE }",
        completed_cpp="int main() { return 0; }",
        hints=["h1", "h2"],
        takeaway="Takeaway",
        rubric={"core_insight": "x", "required_complexity": "O(N)", "common_mistakes": [], "valid_alternatives": []},
        topics=["dp"],
        is_flagged=True,
    )

    rng = random.Random(42)

    # band="all" draws across both platforms and skips flagged source
    drawn_ids = {
        draw_random_source_problem(
            ProblemFilter(platform="both", band="all"),
            rng=rng,
        ).id
        for _ in range(40)
    }
    assert drawn_ids == {cf_dp.id, ac_beginner.id, ac_untagged.id}

    # platform="atcoder" + band="custom" accepts CF-scale min/max and converts internally to AtCoder raw_difficulty
    picked_ac_mid = draw_random_source_problem(
        ProblemFilter(platform="atcoder", band="custom", min_rating=1150, max_rating=1250),
        rng=rng,
    )
    assert picked_ac_mid.id == ac_untagged.id

    # CF min=800 includes negative raw_difficulty beginner AtCoder problems
    picked_ac_beg = draw_random_source_problem(
        ProblemFilter(platform="atcoder", band="custom", min_rating=800, max_rating=950),
        rng=rng,
    )
    assert picked_ac_beg.id == ac_beginner.id

    # exclude_source_ids excludes already-seen problems
    picked_only_cf = draw_random_source_problem(
        ProblemFilter(
            platform="both",
            band="all",
            exclude_source_ids={ac_beginner.id, ac_untagged.id},
        ),
        rng=rng,
    )
    assert picked_only_cf.id == cf_dp.id

    # Exhausting all matches raises exhausted
    with pytest.raises(NoEligibleProblemError) as exc_exhausted:
        draw_random_source_problem(
            ProblemFilter(
                platform="both",
                band="all",
                exclude_source_ids={cf_dp.id, ac_beginner.id, ac_untagged.id},
            ),
            rng=rng,
        )
    assert exc_exhausted.value.reason == "exhausted"

    # AtCoder + Topic with no tagged AtCoder problems raises empty_atcoder_topic
    with pytest.raises(NoEligibleProblemError) as exc_ac_topic:
        draw_random_source_problem(
            ProblemFilter(platform="atcoder", band="all", topic="dp"),
            rng=rng,
        )
    assert exc_ac_topic.value.reason == "empty_atcoder_topic"


def test_draw_random_source_problems_validates_pool_size_upfront(db, make_source_problem):
    from trainer.problem_bank import draw_random_source_problems

    p1 = make_source_problem(
        external_id="cf:1200A",
        platform=SourceProblem.Platform.CODEFORCES,
        raw_difficulty=1200,
        normalized_difficulty=1200,
        topics=["dp"],
    )
    p2 = make_source_problem(
        external_id="cf:1300A",
        platform=SourceProblem.Platform.CODEFORCES,
        raw_difficulty=1300,
        normalized_difficulty=1300,
        topics=["dp"],
    )
    make_source_problem(
        external_id="ac:abc301_c",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=600,
        normalized_difficulty=normalize_atcoder_difficulty(600),
        topics=[],
    )

    rng = random.Random(11)
    drawn = draw_random_source_problems(
        ProblemFilter(platform="codeforces", band="all", topic="dp"),
        count=2,
        rng=rng,
    )
    assert {p.id for p in drawn} == {p1.id, p2.id}

    with pytest.raises(NoEligibleProblemError) as exc_short:
        draw_random_source_problems(
            ProblemFilter(platform="codeforces", band="all", topic="dp"),
            count=3,
            rng=rng,
        )
    assert exc_short.value.reason == "insufficient"
    assert "2" in str(exc_short.value) and "3" in str(exc_short.value)

    with pytest.raises(NoEligibleProblemError) as exc_none:
        draw_random_source_problems(
            ProblemFilter(platform="codeforces", band="hard", topic="dp"),
            count=2,
            rng=rng,
        )
    assert exc_none.value.reason == "no_match"

    with pytest.raises(NoEligibleProblemError) as exc_ac:
        draw_random_source_problems(
            ProblemFilter(platform="atcoder", band="all", topic="dp"),
            count=2,
            rng=rng,
        )
    assert exc_ac.value.reason == "empty_atcoder_topic"


def test_multi_topic_or_filtering_and_failure_reasons(db, make_source_problem):
    from trainer.problem_bank import draw_random_source_problems

    p_dp = make_source_problem(
        external_id="cf:1300DP",
        platform=SourceProblem.Platform.CODEFORCES,
        raw_difficulty=1300,
        normalized_difficulty=1300,
        topics=["dp"],
    )
    p_greedy = make_source_problem(
        external_id="cf:1400GR",
        platform=SourceProblem.Platform.CODEFORCES,
        raw_difficulty=1400,
        normalized_difficulty=1400,
        topics=["greedy"],
    )
    p_both = make_source_problem(
        external_id="cf:1450DG",
        platform=SourceProblem.Platform.CODEFORCES,
        raw_difficulty=1450,
        normalized_difficulty=1450,
        topics=["dp", "greedy"],
    )
    p_graphs = make_source_problem(
        external_id="cf:1350GRAPH",
        platform=SourceProblem.Platform.CODEFORCES,
        raw_difficulty=1350,
        normalized_difficulty=1350,
        topics=["graphs"],
    )
    make_source_problem(
        external_id="ac:abc330_c",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=600,
        normalized_difficulty=normalize_atcoder_difficulty(600),
        topics=[],
    )

    f = ProblemFilter(platform="codeforces", band="all", topics=(" DP ", "greedy", "dp", "random", ""))
    assert f.effective_topics == ("dp", "greedy")

    rng = random.Random(19)
    drawn = draw_random_source_problems(f, count=3, rng=rng)
    assert {p.id for p in drawn} == {p_dp.id, p_greedy.id, p_both.id}
    assert p_graphs.id not in {p.id for p in drawn}

    # Single-draw helper also honors multi-topic OR matching
    seen_single = {draw_random_source_problem(f, rng=rng).id for _ in range(30)}
    assert seen_single == {p_dp.id, p_greedy.id, p_both.id}

    # Asking for 4 when union only has 3 -> insufficient
    with pytest.raises(NoEligibleProblemError) as exc_short:
        draw_random_source_problems(f, count=4, rng=rng)
    assert exc_short.value.reason == "insufficient"
    assert "3" in str(exc_short.value) and "4" in str(exc_short.value)

    # Zero match across multiple topics -> no_match
    with pytest.raises(NoEligibleProblemError) as exc_none:
        draw_random_source_problems(
            ProblemFilter(platform="codeforces", band="all", topics=("fft", "flows")),
            count=2,
            rng=rng,
        )
    assert exc_none.value.reason == "no_match"

    # AtCoder untagged multi-topic -> empty_atcoder_topic mentioning both tags
    with pytest.raises(NoEligibleProblemError) as exc_ac:
        draw_random_source_problems(
            ProblemFilter(platform="atcoder", band="all", topics=("dp", "greedy")),
            count=2,
            rng=rng,
        )
    assert exc_ac.value.reason == "empty_atcoder_topic"
    assert "dp" in str(exc_ac.value) and "greedy" in str(exc_ac.value)


def test_draw_random_source_problem_rated_mode_targets_window_and_widens(db, make_source_problem):
    near = make_source_problem(external_id="cf:near", raw_difficulty=900, normalized_difficulty=900, topics=["greedy"])
    mid = make_source_problem(external_id="cf:mid", raw_difficulty=1100, normalized_difficulty=1100, topics=["dp"])
    far = make_source_problem(external_id="cf:far", raw_difficulty=1800, normalized_difficulty=1800, topics=["trees"])

    rng = random.Random(7)
    # Within primary [-50, +150] of 850 ([800, 1000]) -> picks `near` (900)
    picked1 = draw_random_source_problem(
        ProblemFilter(platform="both", band="rated", player_rating=850, topic="dp"),
        rng=rng,
    )
    assert picked1.id == near.id

    # Once `near` is seen, widens to fallback [-100, +300] ([800, 1150]) -> picks `mid` (1100)
    picked2 = draw_random_source_problem(
        ProblemFilter(
            platform="both",
            band="rated",
            player_rating=850,
            exclude_source_ids={near.id},
        ),
        rng=rng,
    )
    assert picked2.id == mid.id

    # Once `near` and `mid` are seen, widens to full pool -> picks `far` (1800)
    picked3 = draw_random_source_problem(
        ProblemFilter(platform="both", band="rated", player_rating=850, exclude_source_ids={near.id, mid.id}),
        rng=rng,
    )
    assert picked3.id == far.id


def test_draw_random_source_problem_rated_mode_uses_asymmetric_stretch_window(
    db, make_source_problem
):
    too_easy = make_source_problem(
        external_id="cf:1100_easy", raw_difficulty=1100, normalized_difficulty=1100
    )
    stretch = make_source_problem(
        external_id="cf:1300_stretch", raw_difficulty=1300, normalized_difficulty=1300
    )
    far = make_source_problem(
        external_id="cf:1800_far", raw_difficulty=1800, normalized_difficulty=1800
    )

    # At Elo 1200, primary window is [1150, 1350]: skips 1100 (-100) and picks 1300 (+100)
    for seed in range(10):
        picked = draw_random_source_problem(
            ProblemFilter(platform="both", band="rated", player_rating=1200),
            rng=random.Random(seed),
        )
        assert picked.id == stretch.id

    # Once primary [1150, 1350] is exhausted, fallback [1100, 1500] picks 1100 before far (1800)
    picked_fallback = draw_random_source_problem(
        ProblemFilter(
            platform="both",
            band="rated",
            player_rating=1200,
            exclude_source_ids={stretch.id},
        ),
        rng=random.Random(1),
    )
    assert picked_fallback.id == too_easy.id

    # Once fallback is also exhausted, draws from full pool -> far (1800)
    picked_full = draw_random_source_problem(
        ProblemFilter(
            platform="both",
            band="rated",
            player_rating=1200,
            exclude_source_ids={stretch.id, too_easy.id},
        ),
        rng=random.Random(1),
    )
    assert picked_full.id == far.id


def test_seed_starter_problems_is_idempotent_and_covers_both_platforms_and_bands(db):
    created = seed_starter_problems()
    assert created >= 16
    assert seed_starter_problems() == 0
    assert SourceProblem.objects.filter(platform=SourceProblem.Platform.CODEFORCES).exists()
    assert SourceProblem.objects.filter(platform=SourceProblem.Platform.ATCODER).exists()
    for low, high in DIFFICULTY_BANDS.values():
        assert SourceProblem.objects.filter(
            normalized_difficulty__gte=low,
            normalized_difficulty__lte=high,
        ).exists()


def test_import_topics_map_merges_valid_topics_only(db, make_source_problem):
    ac = make_source_problem(
        external_id="ac:abc250_d",
        platform=SourceProblem.Platform.ATCODER,
        topics=["math"],
    )
    updated = import_topics_map(
        {
            "ac:abc250_d": ["Number Theory", "binary search", "not_a_real_tag", "interactive", "math"],
            "ac:does_not_exist": ["dp"],
        }
    )
    assert updated == 1
    ac.refresh_from_db()
    assert ac.topics == ["binary search", "math", "number theory"]


def test_models_support_packs_reports_and_daily_usage(db, make_source_problem):
    src = make_source_problem(external_id="cf:2000A")
    puzzle = Puzzle.objects.create(
        source_problem=src,
        prompt_version=CURRENT_PROMPT_VERSION,
        brief="Brief",
        focus_prompt="Focus",
        cpp_snippet="int main() { // TODO - CODE HERE }",
        completed_cpp="int main() { return 0; }",
        hints=["h1", "h2"],
        takeaway="Takeaway",
        rubric={"core_insight": "x", "required_complexity": "O(N)", "common_mistakes": [], "valid_alternatives": []},
        topics=["dp"],
    )
    assert len(puzzle.id) == 8
    pack = Pack.objects.create(title="Tuesday DP", blind_mode=True)
    assert len(pack.code) == 8
    PackPuzzle.objects.create(pack=pack, puzzle=puzzle, position=0)
    PuzzleReport.objects.create(puzzle=puzzle, reason=PuzzleReport.Reason.WRONG_SOLUTION)
    usage = DailyAIUsage.objects.create(date="2026-12-14", generation_calls=2, coaching_calls=5)
    assert usage.total_calls == 7
