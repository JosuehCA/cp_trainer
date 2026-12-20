from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from trainer.ai.provider import AIGenerationError, FakeLLMProvider
from trainer.ai.schemas import CoachReplySchema, HintsSchema, TakeawaySchema
from trainer.models import SourceProblem


@pytest.fixture
def override_fake_provider(monkeypatch):
    def _set(provider):
        monkeypatch.setattr("trainer.views.get_default_provider", lambda: provider)
        return provider

    return _set


class _ExplodingProvider:
    def generate_structured(self, *args, **kwargs):
        raise AssertionError("No AI call should be made on this endpoint!")


def test_home_page_renders_rated_practice_filters_blind_toggle_and_no_python_toggle(client, db):
    response = client.get("/")
    assert response.status_code == 200
    body = response.content.decode("utf-8")
    assert "Rated" in body
    assert "Practice" in body
    assert "All ratings" in body
    assert "Hide rating" in body
    assert "Codeforces" in body
    assert "AtCoder" in body
    assert "two pointers" in body
    assert "2-sat" in body
    assert "prefetched_puzzle_id" not in body
    # No Python snippet toggle anywhere in the page
    assert "python_snippet" not in body.lower()
    assert ">Python<" not in body


def test_draw_shared_and_pack_endpoints_make_zero_ai_calls_and_prefetch_removed(
    client, db, club_admin_user, make_source_problem, override_fake_provider
):
    for i in range(3):
        make_source_problem(external_id=f"cf:150{i}X", raw_difficulty=1500, normalized_difficulty=1500)
    override_fake_provider(_ExplodingProvider())

    # 1. Draw puzzle -> 0 AI calls
    draw_resp = client.post("/api/puzzles/next", {"mode": "practice", "band": "all"})
    assert draw_resp.status_code == 200
    puzzle_id = re.search(r'data-puzzle-id="([a-z0-9]{8})"', draw_resp.content.decode()).group(1)

    # 2. Shared puzzle -> 0 AI calls
    shared_resp = client.get(f"/p/{puzzle_id}")
    assert shared_resp.status_code == 200

    # 3. Pack preview & swap (as Club Admin) -> 0 AI calls
    client.force_login(club_admin_user)
    preview_resp = client.post(
        "/club/api/packs/preview",
        {"band": "all", "platform": "both", "count": "2", "title": "Instant Pack"},
    )
    assert preview_resp.status_code == 200
    pub_html = preview_resp.content.decode().split('id="pack-publish-form"', 1)[1]
    ids = re.findall(r'name="puzzle_ids"\s+value="([a-z0-9]{8})"', pub_html)
    assert len(ids) == 2

    swap_resp = client.post(
        "/club/api/packs/swap",
        {
            "title": "Instant Pack",
            "slot_index": "0",
            "band": "all",
            "platform": "both",
            "puzzle_ids": ids,
        },
    )
    assert swap_resp.status_code == 200

    # 4. Removed background prefetch & retired legacy pack endpoints -> 404
    prefetch_resp = client.post("/api/puzzles/prefetch", {"mode": "practice", "band": "all"})
    assert prefetch_resp.status_code == 404
    assert client.get("/packs/new").status_code == 404
    assert client.post("/api/packs/preview", {"count": "2"}).status_code == 404


def test_no_solution_or_rubric_leaked_in_initial_or_partial_responses_and_lazy_hint_reveal_caching(
    client, db, make_source_problem, override_fake_provider
):
    make_source_problem(external_id="cf:1500Z", raw_difficulty=1500, normalized_difficulty=1500)
    provider = override_fake_provider(
        FakeLLMProvider(
            coach_factory=lambda _: CoachReplySchema(
                status="partial",
                feedback="Close—watch out for O(N^2) runtime.",
                missed_aspect="complexity",
            )
        )
    )

    resp = client.post(
        "/api/puzzles/next",
        {"mode": "practice", "band": "all", "platform": "both"},
    )
    assert resp.status_code == 200
    assert len(provider.calls) == 0  # 0 AI calls to open!
    html = resp.content.decode("utf-8")
    assert "Sample Test Cases" in html
    assert "3\n2 5 1" in html
    assert "Sample explanation" in html
    assert '<details class="sample-note-details">' in html
    assert "// TODO - CODE HERE" not in html
    assert "language-cpp" not in html
    assert "snippet-focus" not in html
    assert "dp[i-2]" not in html
    assert "Define dp[i] as the best score" not in html

    puzzle_id = re.search(r'data-puzzle-id="([a-z0-9]{8})"', html).group(1)

    # Turn 1 partial response: 1 single AI call and still must not leak solution or rubric
    resp_t1 = client.post(
        f"/api/puzzles/{puzzle_id}/attempt",
        {"attempt_number": "1", "answer": "Use a nested loop over j < i", "history": "[]"},
    )
    assert resp_t1.status_code == 200
    assert len(provider.calls) == 1
    html_t1 = resp_t1.content.decode("utf-8")
    assert "watch out for O(N^2)" in html_t1
    assert "dp[i-2]" not in html_t1
    assert "Define dp[i] as the best score" not in html_t1

    # First Hint tap -> 1 lazy AI call (low); second Hint tap -> 0 extra AI calls!
    resp_h1 = client.post(f"/api/puzzles/{puzzle_id}/hint", {"hint_index": "1"})
    assert resp_h1.status_code == 200
    assert len(provider.calls) == 2
    assert provider.calls[-1][0] is HintsSchema
    assert provider.calls[-1][2] == "low"
    assert "Hint 1 of 2" in resp_h1.content.decode("utf-8")

    resp_h2 = client.post(f"/api/puzzles/{puzzle_id}/hint", {"hint_index": "2"})
    assert resp_h2.status_code == 200
    assert len(provider.calls) == 2  # Cached! 0 AI calls!
    assert "Hint 2 of 2" in resp_h2.content.decode("utf-8")

    # First Reveal -> 1 lazy AI call (low); second Reveal -> 0 extra AI calls!
    resp_rev1 = client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "0"})
    assert resp_rev1.status_code == 200
    assert len(provider.calls) == 3
    assert provider.calls[-1][0] is TakeawaySchema
    assert provider.calls[-1][2] == "low"
    html_rev = resp_rev1.content.decode("utf-8")
    assert "Solution Idea" in html_rev
    assert "Completed C++" not in html_rev
    assert "Define dp[i] as the best score" in html_rev
    assert "https://codeforces.com/problemset/problem/" in html_rev

    # Repeat visitor Reveal serves from DB with 0 AI calls
    override_fake_provider(_ExplodingProvider())
    resp_rev2 = client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "0"})
    assert resp_rev2.status_code == 200
    assert "Define dp[i] as the best score" in resp_rev2.content.decode("utf-8")


def test_blind_mode_hides_platform_and_rating_until_resolution(
    client, db, make_source_problem, override_fake_provider
):
    make_source_problem(
        external_id="cf:1750K",
        raw_difficulty=1750,
        normalized_difficulty=1750,
        sample_note="",
    )
    override_fake_provider(FakeLLMProvider())

    resp = client.post(
        "/api/puzzles/next",
        {"mode": "practice", "band": "all", "platform": "codeforces", "blind_mode": "1"},
    )
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "Blind Mode" in html
    assert "Sample explanation" not in html
    assert "<h2>Problem</h2>" in html
    assert "CF 1750" not in html
    assert "1750" not in html  # Must not leak raw/normalized rating even in data-* attributes!

    puzzle_id = re.search(r'data-puzzle-id="([a-z0-9]{8})"', html).group(1)
    rev = client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "1"})
    assert rev.status_code == 200
    assert "CF 1750" in rev.content.decode("utf-8")


def test_shared_puzzle_renders_clean_turn_1_with_client_restore_hook(
    client, db, make_source_problem, override_fake_provider
):
    make_source_problem(external_id="cf:1200S", raw_difficulty=1200, normalized_difficulty=1200)
    override_fake_provider(_ExplodingProvider())

    next_resp = client.post("/api/puzzles/next", {"mode": "practice", "band": "all"})
    puzzle_id = re.search(r'data-puzzle-id="([a-z0-9]{8})"', next_resp.content.decode()).group(1)

    shared = client.get(f"/p/{puzzle_id}")
    assert shared.status_code == 200
    html = shared.content.decode("utf-8")
    assert f'data-puzzle-id="{puzzle_id}"' in html
    assert "Turn 1 of 3" in html
    assert "dp[i - 2]" not in html
    assert 'data-shared-puzzle="1"' in html


def test_empty_pool_and_atcoder_topic_return_clear_empty_state(
    client, db, make_source_problem, override_fake_provider
):
    make_source_problem(
        external_id="ac:abc299_d",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=500,
        normalized_difficulty=1120,
        topics=[],
    )
    override_fake_provider(_ExplodingProvider())

    resp = client.post(
        "/api/puzzles/next",
        {"mode": "practice", "band": "all", "platform": "atcoder", "topic": "dp"},
    )
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "AtCoder" in html
    assert "automatically" in html.lower() or "tagged" in html.lower()


def test_attempt_hint_and_reveal_ai_errors_handle_gracefully_and_preserve_draft(
    client, db, make_source_problem, override_fake_provider
):
    make_source_problem(external_id="cf:1300E", raw_difficulty=1300, normalized_difficulty=1300)
    next_resp = client.post("/api/puzzles/next", {"mode": "practice", "band": "all"})
    puzzle_id = re.search(r'data-puzzle-id="([a-z0-9]{8})"', next_resp.content.decode()).group(1)

    class _FailingProvider:
        def generate_structured(self, *args, **kwargs):
            raise AIGenerationError("Upstream timeout")

    override_fake_provider(_FailingProvider())
    draft = "My detailed DP transition idea that should never be lost"
    resp = client.post(
        f"/api/puzzles/{puzzle_id}/attempt",
        {"attempt_number": "1", "answer": draft, "history": "[]"},
    )
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert draft in html
    assert "retry" in html.lower() or "busy" in html.lower() or "failed" in html.lower()

    # Uncached Hint error renders warning banner (not a .hint-card)
    hint_err = client.post(f"/api/puzzles/{puzzle_id}/hint", {"hint_index": "1"})
    assert hint_err.status_code == 200
    hint_html = hint_err.content.decode("utf-8")
    assert "Could not load hint" in hint_html
    assert "hint-card" not in hint_html

    # Uncached Reveal error renders warning banner (not a resolution card)
    rev_err = client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "0"})
    assert rev_err.status_code == 200
    rev_html = rev_err.content.decode("utf-8")
    assert "Could not reveal solution" in rev_html
    assert 'data-resolution-card="1"' not in rev_html


def test_cached_hint_and_reveal_bypass_daily_budget_and_rate_limit(
    client, db, settings, make_source_problem, override_fake_provider
):
    make_source_problem(external_id="cf:1350C", raw_difficulty=1350, normalized_difficulty=1350)
    override_fake_provider(FakeLLMProvider())
    next_resp = client.post("/api/puzzles/next", {"mode": "practice", "band": "all"})
    puzzle_id = re.search(r'data-puzzle-id="([a-z0-9]{8})"', next_resp.content.decode()).group(1)

    # Uncached Hint & Reveal return HTTP 429 when daily AI budget is 0
    settings.DAILY_AI_BUDGET = 0
    assert client.post(f"/api/puzzles/{puzzle_id}/hint", {"hint_index": "1"}).status_code == 429
    assert client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "0"}).status_code == 429

    # Restore budget and warm hint & takeaway caches
    settings.DAILY_AI_BUDGET = 100
    assert client.post(f"/api/puzzles/{puzzle_id}/hint", {"hint_index": "1"}).status_code == 200
    assert client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "0"}).status_code == 200

    # Exhaust daily budget and swap in exploding provider -> cached hint & reveal STILL work!
    settings.DAILY_AI_BUDGET = 0
    override_fake_provider(_ExplodingProvider())
    h2 = client.post(f"/api/puzzles/{puzzle_id}/hint", {"hint_index": "2"})
    assert h2.status_code == 200
    assert "Hint 2 of 2" in h2.content.decode("utf-8")

    rev2 = client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "0"})
    assert rev2.status_code == 200
    assert "Solution Idea" in rev2.content.decode("utf-8")


def test_pack_builder_requires_club_admin_and_published_pack_is_public(
    client, db, trainee_user, club_admin_user, make_source_problem, override_fake_provider
):
    for i in range(4):
        make_source_problem(external_id=f"cf:140{i}A", raw_difficulty=1400, normalized_difficulty=1400)
    override_fake_provider(_ExplodingProvider())

    # Guest POST -> 403
    denied = client.post(
        "/club/api/packs/preview",
        {"band": "all", "platform": "both", "count": "2"},
    )
    assert denied.status_code == 403

    # Regular trainee -> 403
    client.force_login(trainee_user)
    assert client.get("/club/packs/new").status_code == 403
    assert client.post(
        "/club/api/packs/preview",
        {"band": "all", "platform": "both", "count": "2"},
    ).status_code == 403

    # Club Admin -> 200 preview with Swap buttons (0 AI calls!)
    client.force_login(club_admin_user)
    ok_preview = client.post(
        "/club/api/packs/preview",
        {"band": "all", "platform": "both", "count": "2", "title": "Club Night"},
    )
    assert ok_preview.status_code == 200
    preview_html = ok_preview.content.decode("utf-8")
    assert "Swap" in preview_html

    pub_form_html = preview_html.split('id="pack-publish-form"', 1)[1]
    ids = re.findall(r'name="puzzle_ids"\s+value="([a-z0-9]{8})"', pub_form_html)
    assert len(ids) == 2
    assert len(set(ids)) == 2

    # Publish as Club Admin
    pub = client.post(
        "/club/api/packs",
        {"title": "Club Night", "puzzle_ids": ids, "blind_mode": "1"},
    )
    assert pub.status_code == 200
    pub_html = pub.content.decode("utf-8")
    pack_match = re.search(r"/pack/([a-z0-9]{8})", pub_html)
    assert pack_match is not None
    pack_code = pack_match.group(1)

    # Public Pack Runner opens as guest with zero login and zero AI calls!
    client.logout()
    runner = client.get(f"/pack/{pack_code}")
    assert runner.status_code == 200
    runner_html = runner.content.decode("utf-8")
    assert "Club Night" in runner_html
    assert "Puzzle 1 of 2" in runner_html
    assert "Blind Mode" in runner_html
    assert 'data-shared-puzzle="1"' in runner_html


def test_health_check_executes_select_1_and_returns_ok(client, db):
    resp = client.get("/health/")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


def test_attempt_endpoint_nat_40_students_pass_while_single_client_gets_429(
    client, db, settings, make_source_problem, override_fake_provider, monkeypatch
):
    from django.test import Client
    from trainer.throttling import SlidingWindowLimiter

    settings.CLIENT_AI_LIMIT_PER_MIN = 3
    settings.IP_AI_LIMIT_PER_MIN = 240
    limiter = SlidingWindowLimiter(clock=lambda: 1000.0)
    monkeypatch.setattr("trainer.throttling._DEFAULT_LIMITER", limiter)

    make_source_problem(external_id="cf:1550N", raw_difficulty=1550, normalized_difficulty=1550)
    override_fake_provider(FakeLLMProvider())
    next_resp = client.post("/api/puzzles/next", {"mode": "practice", "band": "all"})
    puzzle_id = re.search(r'data-puzzle-id="([a-z0-9]{8})"', next_resp.content.decode()).group(1)

    # 40 distinct school Wi-Fi students behind one NAT IP each succeed
    for i in range(40):
        c = Client()
        c.cookies["cp_client_id"] = f"school-student-token-{i:02d}"
        r = c.post(
            f"/api/puzzles/{puzzle_id}/attempt",
            {"attempt_number": "1", "answer": "dp idea", "history": "[]"},
            HTTP_X_FORWARDED_FOR="203.0.113.55",
        )
        assert r.status_code == 200

    # A single client spamming past per-client cap gets HTTP 429 and preserves draft!
    spammer = Client()
    spammer.cookies["cp_client_id"] = "spammer-client-token-01"
    for _ in range(3):
        r = spammer.post(
            f"/api/puzzles/{puzzle_id}/attempt",
            {"attempt_number": "1", "answer": "spam", "history": "[]"},
            HTTP_X_FORWARDED_FOR="203.0.113.55",
        )
        assert r.status_code == 200

    blocked = spammer.post(
        f"/api/puzzles/{puzzle_id}/attempt",
        {"attempt_number": "1", "answer": "preserve-my-draft-on-429", "history": "[]"},
        HTTP_X_FORWARDED_FOR="203.0.113.55",
    )
    assert blocked.status_code == 429
    assert "preserve-my-draft-on-429" in blocked.content.decode("utf-8")


def test_failed_pack_swap_preserves_existing_preview_and_publish_form(
    client, db, club_admin_user, make_source_problem, override_fake_provider
):
    client.force_login(club_admin_user)
    # Only 2 eligible problems exist -> preview(2) uses both, so Swap has no spare problem!
    make_source_problem(external_id="cf:1410A", raw_difficulty=1400, normalized_difficulty=1400)
    make_source_problem(external_id="cf:1410B", raw_difficulty=1400, normalized_difficulty=1400)
    override_fake_provider(_ExplodingProvider())

    preview = client.post(
        "/club/api/packs/preview",
        {"band": "all", "platform": "both", "count": "2", "title": "Two Only"},
    )
    assert preview.status_code == 200

    pub_html = preview.content.decode("utf-8").split('id="pack-publish-form"', 1)[1]
    ids = re.findall(r'name="puzzle_ids"\s+value="([a-z0-9]{8})"', pub_html)
    assert len(ids) == 2

    swap_resp = client.post(
        "/club/api/packs/swap",
        {
            "title": "Two Only",
            "slot_index": "0",
            "band": "all",
            "platform": "both",
            "puzzle_ids": ids,
        },
    )
    assert swap_resp.status_code == 200
    html = swap_resp.content.decode("utf-8")
    # Must show swap error banner AND preserve the existing preview + publish form!
    assert "Swap failed" in html
    assert 'id="pack-publish-form"' in html
    for pid in ids:
        assert f'value="{pid}"' in html


def test_pack_preview_and_swap_honor_filters_without_explicit_mode_param(
    client, db, club_admin_user, make_source_problem, override_fake_provider
):
    from trainer.models import Puzzle

    client.force_login(club_admin_user)
    dp_sources = [
        make_source_problem(
            external_id=f"cf:90{i}A",
            raw_difficulty=900,
            normalized_difficulty=900,
            topics=["dp"],
        )
        for i in range(3)
    ]
    dp_source_ids = {s.id for s in dp_sources}
    for i in range(5):
        make_source_problem(
            external_id=f"cf:210{i}G",
            raw_difficulty=2100,
            normalized_difficulty=2100,
            topics=["graphs"],
        )
    override_fake_provider(_ExplodingProvider())

    # Omit `mode=practice`: pack endpoints are always practice draws and must not drop filters
    preview = client.post(
        "/club/api/packs/preview",
        {
            "band": "warmup",
            "platform": "codeforces",
            "topic": "dp",
            "count": "2",
            "title": "DP Warm-up",
        },
    )
    assert preview.status_code == 200
    preview_html = preview.content.decode("utf-8")
    assert 'name="band" value="warmup"' in preview_html
    assert 'name="topics" value="dp"' in preview_html

    pub_html = preview_html.split('id="pack-publish-form"', 1)[1]
    ids = re.findall(r'name="puzzle_ids"\s+value="([a-z0-9]{8})"', pub_html)
    assert len(ids) == 2
    drawn_source_ids = set(Puzzle.objects.filter(pk__in=ids).values_list("source_problem_id", flat=True))
    assert drawn_source_ids.issubset(dp_source_ids)

    swap_resp = client.post(
        "/club/api/packs/swap",
        {
            "title": "DP Warm-up",
            "slot_index": "0",
            "band": "warmup",
            "platform": "codeforces",
            "topic": "dp",
            "puzzle_ids": ids,
        },
    )
    assert swap_resp.status_code == 200
    swap_pub_html = swap_resp.content.decode("utf-8").split('id="pack-publish-form"', 1)[1]
    swapped_ids = re.findall(r'name="puzzle_ids"\s+value="([a-z0-9]{8})"', swap_pub_html)
    assert len(swapped_ids) == 2
    swapped_source_ids = set(
        Puzzle.objects.filter(pk__in=swapped_ids).values_list("source_problem_id", flat=True)
    )
    assert swapped_source_ids.issubset(dp_source_ids)
    assert swapped_ids[0] != ids[0]


def test_pack_preview_failure_paths_report_clear_errors_without_creating_puzzles(
    client, db, club_admin_user, make_source_problem, override_fake_provider
):
    from trainer.models import Puzzle

    client.force_login(club_admin_user)
    make_source_problem(external_id="cf:1300D1", raw_difficulty=1300, normalized_difficulty=1300, topics=["dp"])
    make_source_problem(external_id="cf:1350D2", raw_difficulty=1350, normalized_difficulty=1350, topics=["dp"])
    make_source_problem(
        external_id="ac:abc310_a",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=500,
        normalized_difficulty=1120,
        topics=[],
    )
    override_fake_provider(_ExplodingProvider())

    # 1. Fewer matching puzzles than requested (2 available, 4 requested)
    short = client.post(
        "/club/api/packs/preview",
        {"platform": "codeforces", "band": "all", "topic": "dp", "count": "4", "title": "Short"},
    )
    assert short.status_code == 200
    short_html = short.content.decode("utf-8")
    assert "Could not build preview" in short_html
    assert 'data-empty-reason="insufficient"' in short_html
    assert "2" in short_html and "4" in short_html
    assert "resetting history" not in short_html.lower()
    assert Puzzle.objects.count() == 0

    # 2. Zero matching puzzles
    none_resp = client.post(
        "/club/api/packs/preview",
        {"platform": "codeforces", "band": "hard", "topic": "dp", "count": "2", "title": "Empty"},
    )
    assert none_resp.status_code == 200
    none_html = none_resp.content.decode("utf-8")
    assert "Could not build preview" in none_html
    assert 'data-empty-reason="no_match"' in none_html

    # 3. AtCoder untagged topic
    ac_resp = client.post(
        "/club/api/packs/preview",
        {"platform": "atcoder", "band": "all", "topic": "dp", "count": "2", "title": "AC DP"},
    )
    assert ac_resp.status_code == 200
    ac_html = ac_resp.content.decode("utf-8")
    assert 'data-empty-reason="empty_atcoder_topic"' in ac_html

    # 4. Invalid pack size (< 2 or > 8)
    for bad_count in ("1", "9"):
        bad = client.post(
            "/club/api/packs/preview",
            {"platform": "both", "band": "all", "count": bad_count, "title": "Bad Size"},
        )
        assert bad.status_code == 200
        assert "Could not build preview" in bad.content.decode("utf-8")
    assert Puzzle.objects.count() == 0


def test_pack_builder_page_renders_custom_minmax_controls_and_js_wiring(client, db, club_admin_user):
    client.force_login(club_admin_user)
    resp = client.get("/club/packs/new")
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert 'value="custom"' in body
    assert 'id="pack-custom-range-row"' in body
    assert 'name="min_rating"' in body
    assert 'name="max_rating"' in body
    assert "passphrase" not in body.lower()

    js = (
        Path(__file__).resolve().parent.parent
        / "trainer"
        / "static"
        / "trainer"
        / "js"
        / "app.js"
    ).read_text(encoding="utf-8")
    assert "pack-band" in js
    assert "pack-custom-range-row" in js


def test_pack_preview_and_swap_custom_minmax_range_and_shortage_failures(
    client, db, club_admin_user, make_source_problem, override_fake_provider
):
    from trainer.models import Puzzle
    from trainer.problem_bank import normalize_atcoder_difficulty

    client.force_login(club_admin_user)
    cf_low = make_source_problem(external_id="cf:900M", raw_difficulty=900, normalized_difficulty=900)
    cf_in = [
        make_source_problem(external_id="cf:1250M", raw_difficulty=1250, normalized_difficulty=1250),
        make_source_problem(external_id="cf:1350M", raw_difficulty=1350, normalized_difficulty=1350),
        make_source_problem(external_id="cf:1450M", raw_difficulty=1450, normalized_difficulty=1450),
    ]
    cf_in_ids = {s.id for s in cf_in}
    make_source_problem(external_id="cf:2000M", raw_difficulty=2000, normalized_difficulty=2000)

    ac_in = [
        make_source_problem(
            external_id="ac:abc320_c",
            platform=SourceProblem.Platform.ATCODER,
            raw_difficulty=700,
            normalized_difficulty=normalize_atcoder_difficulty(700),
            topics=[],
        ),
        make_source_problem(
            external_id="ac:abc320_d",
            platform=SourceProblem.Platform.ATCODER,
            raw_difficulty=850,
            normalized_difficulty=normalize_atcoder_difficulty(850),
            topics=[],
        ),
    ]
    ac_in_ids = {s.id for s in ac_in}
    make_source_problem(
        external_id="ac:abc320_f",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=1500,
        normalized_difficulty=normalize_atcoder_difficulty(1500),
        topics=[],
    )
    override_fake_provider(_ExplodingProvider())

    # 1. Shortage failure in narrow custom range (only 1 CF problem in 1200..1300, need 2) -> 0 Puzzles created
    short = client.post(
        "/club/api/packs/preview",
        {
            "platform": "codeforces",
            "band": "custom",
            "min_rating": "1200",
            "max_rating": "1300",
            "count": "2",
            "title": "Too Narrow",
        },
    )
    assert short.status_code == 200
    short_html = short.content.decode("utf-8")
    assert 'data-empty-reason="insufficient"' in short_html
    assert "1" in short_html and "2" in short_html
    assert Puzzle.objects.count() == 0

    # 2. Empty custom range -> no_match
    empty = client.post(
        "/club/api/packs/preview",
        {
            "platform": "codeforces",
            "band": "custom",
            "min_rating": "2400",
            "max_rating": "2800",
            "count": "2",
            "title": "Empty Range",
        },
    )
    assert empty.status_code == 200
    assert 'data-empty-reason="no_match"' in empty.content.decode("utf-8")
    assert Puzzle.objects.count() == 0

    # 3. Valid custom range (with inverted min > max auto-normalized) preserves range across swap
    preview = client.post(
        "/club/api/packs/preview",
        {
            "platform": "codeforces",
            "band": "custom",
            "min_rating": "1500",
            "max_rating": "1200",
            "count": "2",
            "title": "Mid Range",
        },
    )
    assert preview.status_code == 200
    html = preview.content.decode("utf-8")
    assert 'name="band" value="custom"' in html
    assert 'name="min_rating" value="1200"' in html
    assert 'name="max_rating" value="1500"' in html

    pub_html = html.split('id="pack-publish-form"', 1)[1]
    ids = re.findall(r'name="puzzle_ids"\s+value="([a-z0-9]{8})"', pub_html)
    assert len(ids) == 2
    drawn_sources = set(Puzzle.objects.filter(pk__in=ids).values_list("source_problem_id", flat=True))
    assert drawn_sources.issubset(cf_in_ids)
    assert cf_low.id not in drawn_sources

    swap_resp = client.post(
        "/club/api/packs/swap",
        {
            "title": "Mid Range",
            "slot_index": "0",
            "platform": "codeforces",
            "band": "custom",
            "min_rating": "1200",
            "max_rating": "1500",
            "puzzle_ids": ids,
        },
    )
    assert swap_resp.status_code == 200
    swap_html = swap_resp.content.decode("utf-8")
    assert 'name="min_rating" value="1200"' in swap_html
    assert 'name="max_rating" value="1500"' in swap_html
    swap_ids = re.findall(
        r'name="puzzle_ids"\s+value="([a-z0-9]{8})"',
        swap_html.split('id="pack-publish-form"', 1)[1],
    )
    assert set(
        Puzzle.objects.filter(pk__in=swap_ids).values_list("source_problem_id", flat=True)
    ).issubset(cf_in_ids)
    assert swap_ids[0] != ids[0]

    # 4. AtCoder custom range converts CF-scale min/max internally
    ac_preview = client.post(
        "/club/api/packs/preview",
        {
            "platform": "atcoder",
            "band": "custom",
            "min_rating": "1200",
            "max_rating": "1450",
            "count": "2",
            "title": "AC Mid",
        },
    )
    assert ac_preview.status_code == 200
    ac_ids = re.findall(
        r'name="puzzle_ids"\s+value="([a-z0-9]{8})"',
        ac_preview.content.decode("utf-8").split('id="pack-publish-form"', 1)[1],
    )
    assert set(
        Puzzle.objects.filter(pk__in=ac_ids).values_list("source_problem_id", flat=True)
    ) == ac_in_ids

    # 5. Swap on AtCoder custom range with no spares left preserves preview and reports Swap failed
    ac_swap = client.post(
        "/club/api/packs/swap",
        {
            "title": "AC Mid",
            "slot_index": "0",
            "platform": "atcoder",
            "band": "custom",
            "min_rating": "1200",
            "max_rating": "1450",
            "puzzle_ids": ac_ids,
        },
    )
    assert ac_swap.status_code == 200
    ac_swap_html = ac_swap.content.decode("utf-8")
    assert "Swap failed" in ac_swap_html
    assert 'id="pack-publish-form"' in ac_swap_html
    for pid in ac_ids:
        assert f'value="{pid}"' in ac_swap_html


def test_pack_builder_page_renders_multi_topic_checkboxes_and_js_wiring(client, db, club_admin_user):
    client.force_login(club_admin_user)
    resp = client.get("/club/packs/new")
    assert resp.status_code == 200
    body = resp.content.decode("utf-8")
    assert 'id="pack-topic-picker"' in body
    assert "<fieldset" in body and "<legend" in body
    assert 'name="topics"' in body
    assert 'value="dp"' in body
    assert 'value="two pointers"' in body
    assert 'id="pack-topics-clear"' in body
    # Single-select <select name="topic"> replaced by multi-tag checkboxes on pack builder
    assert '<select name="topic"' not in body

    js = (
        Path(__file__).resolve().parent.parent
        / "trainer"
        / "static"
        / "trainer"
        / "js"
        / "app.js"
    ).read_text(encoding="utf-8")
    assert "setupPackTopicPicker" in js


def test_pack_preview_and_swap_multi_tag_or_and_combined_filter_failures(
    client, db, club_admin_user, make_source_problem, override_fake_provider
):
    from trainer.models import Puzzle
    from trainer.problem_bank import normalize_atcoder_difficulty

    client.force_login(club_admin_user)
    dp_in = make_source_problem(
        external_id="cf:1300MT1", raw_difficulty=1300, normalized_difficulty=1300, topics=["dp"]
    )
    gr_in = make_source_problem(
        external_id="cf:1400MT2", raw_difficulty=1400, normalized_difficulty=1400, topics=["greedy"]
    )
    both_in = make_source_problem(
        external_id="cf:1450MT3",
        raw_difficulty=1450,
        normalized_difficulty=1450,
        topics=["dp", "greedy"],
    )
    allowed_ids = {dp_in.id, gr_in.id, both_in.id}
    # Outside rating range (even though tagged dp/greedy)
    make_source_problem(
        external_id="cf:1900MT4", raw_difficulty=1900, normalized_difficulty=1900, topics=["dp"]
    )
    # Inside rating range (wrong topic)
    make_source_problem(
        external_id="cf:1350MT5", raw_difficulty=1350, normalized_difficulty=1350, topics=["graphs"]
    )
    make_source_problem(
        external_id="ac:abc340_c",
        platform=SourceProblem.Platform.ATCODER,
        raw_difficulty=600,
        normalized_difficulty=normalize_atcoder_difficulty(600),
        topics=[],
    )
    override_fake_provider(_ExplodingProvider())

    # 1. Combined multi-tag + custom min-max shortage failure (3 match, need 4) -> 0 Puzzles created
    short = client.post(
        "/club/api/packs/preview",
        {
            "platform": "codeforces",
            "band": "custom",
            "min_rating": "1200",
            "max_rating": "1500",
            "topics": ["dp", "greedy"],
            "count": "4",
            "title": "Too Few Combined",
        },
    )
    assert short.status_code == 200
    short_html = short.content.decode("utf-8")
    assert "Could not build preview" in short_html
    assert 'data-empty-reason="insufficient"' in short_html
    assert "3" in short_html and "4" in short_html
    assert Puzzle.objects.count() == 0

    # 2. Multi-tag zero match -> no_match, 0 Puzzles created
    empty = client.post(
        "/club/api/packs/preview",
        {
            "platform": "codeforces",
            "band": "all",
            "topics": ["fft", "flows"],
            "count": "2",
            "title": "No Matching Tags",
        },
    )
    assert empty.status_code == 200
    assert 'data-empty-reason="no_match"' in empty.content.decode("utf-8")
    assert Puzzle.objects.count() == 0

    # 3. Multi-tag on untagged AtCoder -> empty_atcoder_topic mentioning both tags
    ac_empty = client.post(
        "/club/api/packs/preview",
        {
            "platform": "atcoder",
            "band": "all",
            "topics": ["dp", "greedy"],
            "count": "2",
            "title": "AC Multi",
        },
    )
    assert ac_empty.status_code == 200
    ac_html = ac_empty.content.decode("utf-8")
    assert 'data-empty-reason="empty_atcoder_topic"' in ac_html
    assert "dp" in ac_html and "greedy" in ac_html
    assert Puzzle.objects.count() == 0

    # 4. Valid multi-tag OR + custom range preview preserves ALL selected topics across swap
    preview = client.post(
        "/club/api/packs/preview",
        {
            "platform": "codeforces",
            "band": "custom",
            "min_rating": "1200",
            "max_rating": "1500",
            "topics": ["dp", "greedy"],
            "count": "2",
            "title": "DP + Greedy Pack",
        },
    )
    assert preview.status_code == 200
    preview_html = preview.content.decode("utf-8")
    assert 'name="topics" value="dp"' in preview_html
    assert 'name="topics" value="greedy"' in preview_html
    ids = re.findall(
        r'name="puzzle_ids"\s+value="([a-z0-9]{8})"',
        preview_html.split('id="pack-publish-form"', 1)[1],
    )
    assert len(ids) == 2
    assert set(
        Puzzle.objects.filter(pk__in=ids).values_list("source_problem_id", flat=True)
    ).issubset(allowed_ids)

    # 5. Swap respects BOTH selected topics and custom range
    swap_ok = client.post(
        "/club/api/packs/swap",
        {
            "title": "DP + Greedy Pack",
            "slot_index": "0",
            "platform": "codeforces",
            "band": "custom",
            "min_rating": "1200",
            "max_rating": "1500",
            "topics": ["dp", "greedy"],
            "puzzle_ids": ids,
        },
    )
    assert swap_ok.status_code == 200
    swap_html = swap_ok.content.decode("utf-8")
    assert 'name="topics" value="dp"' in swap_html
    assert 'name="topics" value="greedy"' in swap_html
    swapped_ids = re.findall(
        r'name="puzzle_ids"\s+value="([a-z0-9]{8})"',
        swap_html.split('id="pack-publish-form"', 1)[1],
    )
    assert swapped_ids[0] != ids[0]
    assert set(
        Puzzle.objects.filter(pk__in=swapped_ids).values_list("source_problem_id", flat=True)
    ).issubset(allowed_ids)

    # 6. Swap when all 3 matching puzzles are already in a 3-puzzle pack fails gracefully & preserves preview
    full_preview = client.post(
        "/club/api/packs/preview",
        {
            "platform": "codeforces",
            "band": "custom",
            "min_rating": "1200",
            "max_rating": "1500",
            "topics": ["dp", "greedy"],
            "count": "3",
            "title": "Full 3",
        },
    )
    full_ids = re.findall(
        r'name="puzzle_ids"\s+value="([a-z0-9]{8})"',
        full_preview.content.decode("utf-8").split('id="pack-publish-form"', 1)[1],
    )
    assert len(full_ids) == 3

    swap_exhausted = client.post(
        "/club/api/packs/swap",
        {
            "title": "Full 3",
            "slot_index": "1",
            "platform": "codeforces",
            "band": "custom",
            "min_rating": "1200",
            "max_rating": "1500",
            "topics": ["dp", "greedy"],
            "puzzle_ids": full_ids,
        },
    )
    assert swap_exhausted.status_code == 200
    exhausted_html = swap_exhausted.content.decode("utf-8")
    assert "Swap failed" in exhausted_html
    assert 'id="pack-publish-form"' in exhausted_html
    for pid in full_ids:
        assert f'value="{pid}"' in exhausted_html


def test_frontend_js_pins_htmx_parameters_before_swap_hint_sync_clamped_elo_and_no_prefetch():
    js = (
        Path(__file__).resolve().parent.parent
        / "trainer"
        / "static"
        / "trainer"
        / "js"
        / "app.js"
    ).read_text(encoding="utf-8")
    assert "evt.detail.parameters" in js
    assert "htmx:beforeSwap" in js
    assert "const prev = state.rating;" in js
    assert "data-turn-attempt" in js
    assert "/api/puzzles/prefetch" not in js
    assert "triggerPostEngagementPrefetch" not in js
    # Share button must fall back cleanly off HTTPS (no silent failure)
    assert "legacyCopy" in js
    assert "AbortError" in js
    assert "window.prompt" in js
    # Custom difficulty labels stay on CF scale for all platforms including AtCoder
    assert "AtCoder scale" not in js


def test_pwa_manifest_and_service_worker_served_with_correct_content_types(client):
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert "manifest+json" in manifest["Content-Type"]
    parsed = json.loads(manifest.content.decode("utf-8"))
    assert parsed["display"] == "standalone"

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert "javascript" in sw["Content-Type"]


def test_top_nav_css_prevents_brand_logo_brackets_from_wrapping_on_mobile():
    css = (
        Path(__file__).resolve().parent.parent
        / "trainer"
        / "static"
        / "trainer"
        / "css"
        / "app.css"
    ).read_text(encoding="utf-8")

    def _rule_body(selector: str) -> str:
        match = re.search(rf"{re.escape(selector)}\s*\{{([^}}]*)\}}", css)
        assert match is not None, f"Missing CSS rule for {selector}"
        return match.group(1)

    nav_inner = _rule_body(".top-nav-inner")
    brand = _rule_body(".brand")
    brand_mark = _rule_body(".brand-mark")

    assert "flex-wrap: wrap" in nav_inner
    assert "flex-shrink: 0" in brand
    assert "white-space: nowrap" in brand
    assert "flex-shrink: 0" in brand_mark
    assert "white-space: nowrap" in brand_mark


def test_pack_preview_and_swap_display_problem_title_with_slot_and_platform_label(
    client, db, club_admin_user, make_source_problem, override_fake_provider
):
    from trainer.models import Puzzle

    client.force_login(club_admin_user)
    titles = ["Orac and Models", "Flipping Game", "BerSU Ball"]
    for i, title in enumerate(titles):
        make_source_problem(
            external_id=f"cf:210{i}T",
            title=title,
            raw_difficulty=2100,
            normalized_difficulty=2100,
        )
    override_fake_provider(_ExplodingProvider())

    preview = client.post(
        "/club/api/packs/preview",
        {"platform": "codeforces", "band": "all", "count": "2", "title": "Club Set", "blind_mode": "1"},
    )
    assert preview.status_code == 200
    preview_html = preview.content.decode("utf-8")
    ids = re.findall(
        r'name="puzzle_ids"\s+value="([a-z0-9]{8})"',
        preview_html.split('id="pack-publish-form"', 1)[1],
    )
    assert len(ids) == 2
    by_id = {
        p.id: p.source_problem.title
        for p in Puzzle.objects.select_related("source_problem").filter(pk__in=ids)
    }
    assert f"<strong>#1 (CF 2100): {by_id[ids[0]]}</strong>" in preview_html
    assert f"<strong>#2 (CF 2100): {by_id[ids[1]]}</strong>" in preview_html

    swap = client.post(
        "/club/api/packs/swap",
        {
            "title": "Club Set",
            "slot_index": "0",
            "platform": "codeforces",
            "band": "all",
            "blind_mode": "1",
            "puzzle_ids": ids,
        },
    )
    assert swap.status_code == 200
    swap_html = swap.content.decode("utf-8")
    swapped_ids = re.findall(
        r'name="puzzle_ids"\s+value="([a-z0-9]{8})"',
        swap_html.split('id="pack-publish-form"', 1)[1],
    )
    new_title = Puzzle.objects.select_related("source_problem").get(pk=swapped_ids[0]).source_problem.title
    assert new_title != by_id[ids[0]]
    assert f"<strong>#1 (CF 2100): {new_title}</strong>" in swap_html


def test_streaks_feature_is_removed_from_ui_css_and_client_js(client, db):
    response = client.get("/")
    assert response.status_code == 200
    body = response.content.decode("utf-8")
    assert 'id="nav-rating-pill"' in body
    assert 'id="dlg-rating-val"' in body
    assert 'id="dlg-solved-val"' in body
    assert "nav-streak-pill" not in body
    assert "nav-streak-val" not in body
    assert "dlg-streak-val" not in body
    assert "Daily Streak" not in body
    assert "🔥" not in body

    root = Path(__file__).resolve().parent.parent
    js = (root / "trainer" / "static" / "trainer" / "js" / "app.js").read_text(encoding="utf-8")
    assert "streak" not in js.lower()
    assert "lastSolvedDate" not in js
    assert "todayIso" not in js
    assert "yesterdayIso" not in js
    assert "totalSolved" in js

    css = (root / "trainer" / "static" / "trainer" / "css" / "app.css").read_text(encoding="utf-8")
    match = re.search(r"\.stats-grid\s*\{([^}]*)\}", css)
    assert match is not None
    assert "grid-template-columns: repeat(2, 1fr)" in match.group(1)


def test_hidden_attribute_css_overrides_flex_and_auth_fresh_puzzle_omits_guest_restore_banner(
    client, db, approved_trainee_user, make_source_problem
):
    css = (
        Path(__file__).resolve().parent.parent
        / "trainer"
        / "static"
        / "trainer"
        / "css"
        / "app.css"
    ).read_text(encoding="utf-8")
    match = re.search(r"\[hidden\]\s*\{([^}]*)\}", css)
    assert match is not None, "Missing [hidden] CSS rule to override display: flex/grid"
    assert "display: none !important" in match.group(1)

    make_source_problem(external_id="cf:1200HID", raw_difficulty=1200, normalized_difficulty=1200)
    client.force_login(approved_trainee_user)
    resp = client.post("/api/puzzles/next", {"mode": "practice", "band": "all"})
    assert resp.status_code == 200
    assert "Restored your saved progress on this device." not in resp.content.decode("utf-8")
