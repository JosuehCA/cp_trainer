from __future__ import annotations

import json

import pytest

from trainer.ai.provider import AIGenerationError, FakeLLMProvider
from trainer.ai.schemas import CoachReplySchema
from trainer.models import SourceProblem


@pytest.fixture
def override_fake_provider(monkeypatch):
    def _set(provider):
        monkeypatch.setattr("trainer.views.get_default_provider", lambda: provider)
        return provider

    return _set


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
    # No Python snippet toggle anywhere in the page
    assert "python_snippet" not in body.lower()
    assert ">Python<" not in body


def test_no_solution_or_rubric_leaked_in_initial_or_partial_responses(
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
    html = resp.content.decode("utf-8")
    assert "Sample Test Cases" in html
    assert "3\n2 5 1" in html
    assert "Sample explanation" in html  # Collapsed details toggle shown when sample_note exists
    assert "<details class=\"sample-note-details\">" in html
    assert "// TODO - CODE HERE" not in html  # No C++ snippet spoiler!
    assert "language-cpp" not in html
    assert "snippet-focus" not in html
    assert "dp[i-2]" not in html
    assert "Define dp[i] as the best score" not in html
    assert "rolling variables prev1" not in html

    # Extract puzzle ID from rendered data-puzzle-id attribute
    import re

    match = re.search(r'data-puzzle-id="([a-z0-9]{8})"', html)
    assert match is not None
    puzzle_id = match.group(1)

    # Turn 1 partial response still must not leak solution or rubric
    resp_t1 = client.post(
        f"/api/puzzles/{puzzle_id}/attempt",
        {"attempt_number": "1", "answer": "Use a nested loop over j < i", "history": "[]"},
    )
    assert resp_t1.status_code == 200
    html_t1 = resp_t1.content.decode("utf-8")
    assert "watch out for O(N^2)" in html_t1
    assert "dp[i-2]" not in html_t1
    assert "Define dp[i] as the best score" not in html_t1

    # Reveal unlocks Solution Idea (no C++ code) and original URL (0 extra AI calls)
    calls_before = len(provider.calls)
    resp_rev = client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "0"})
    assert resp_rev.status_code == 200
    html_rev = resp_rev.content.decode("utf-8")
    assert "Solution Idea" in html_rev
    assert "Completed C++" not in html_rev
    assert "Define dp[i] as the best score" in html_rev
    assert "https://codeforces.com/problemset/problem/" in html_rev
    assert len(provider.calls) == calls_before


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

    import re

    puzzle_id = re.search(r'data-puzzle-id="([a-z0-9]{8})"', html).group(1)
    rev = client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "1"})
    assert rev.status_code == 200
    assert "CF 1750" in rev.content.decode("utf-8")


def test_shared_puzzle_renders_clean_turn_1_with_client_restore_hook(
    client, db, make_source_problem, override_fake_provider
):
    make_source_problem(external_id="cf:1200S", raw_difficulty=1200, normalized_difficulty=1200)
    override_fake_provider(FakeLLMProvider())

    next_resp = client.post("/api/puzzles/next", {"mode": "practice", "band": "all"})
    import re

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
    override_fake_provider(FakeLLMProvider())

    resp = client.post(
        "/api/puzzles/next",
        {"mode": "practice", "band": "all", "platform": "atcoder", "topic": "dp"},
    )
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "AtCoder" in html
    assert "automatically" in html.lower() or "tagged" in html.lower()


def test_attempt_ai_error_preserves_user_draft_in_response(
    client, db, make_source_problem, override_fake_provider
):
    make_source_problem(external_id="cf:1300E", raw_difficulty=1300, normalized_difficulty=1300)
    override_fake_provider(FakeLLMProvider())
    next_resp = client.post("/api/puzzles/next", {"mode": "practice", "band": "all"})
    import re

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


def test_pack_builder_requires_passphrase_and_published_pack_is_public(
    client, db, settings, make_source_problem, override_fake_provider
):
    settings.PACK_ADMIN_PASSPHRASE = "officers-only"
    for i in range(4):
        make_source_problem(external_id=f"cf:140{i}A", raw_difficulty=1400, normalized_difficulty=1400)
    override_fake_provider(FakeLLMProvider())

    # Without passphrase -> 403
    denied = client.post(
        "/api/packs/preview",
        {"band": "all", "platform": "both", "count": "2"},
    )
    assert denied.status_code == 403

    # With passphrase -> 200 preview with Swap buttons
    ok_preview = client.post(
        "/api/packs/preview",
        {"band": "all", "platform": "both", "count": "2", "title": "Club Night"},
        HTTP_X_PACK_PASSPHRASE="officers-only",
    )
    assert ok_preview.status_code == 200
    preview_html = ok_preview.content.decode("utf-8")
    assert "Swap" in preview_html

    import re

    pub_form_html = preview_html.split('id="pack-publish-form"', 1)[1]
    ids = re.findall(r'name="puzzle_ids"\s+value="([a-z0-9]{8})"', pub_form_html)
    assert len(ids) == 2
    assert len(set(ids)) == 2

    # Publish with passphrase
    pub = client.post(
        "/api/packs",
        {"title": "Club Night", "puzzle_ids": ids, "blind_mode": "1"},
        HTTP_X_PACK_PASSPHRASE="officers-only",
    )
    assert pub.status_code == 200
    pub_html = pub.content.decode("utf-8")
    pack_match = re.search(r"/pack/([a-z0-9]{8})", pub_html)
    assert pack_match is not None
    pack_code = pack_match.group(1)

    # Public Pack Runner opens with zero passphrase and supports local state restore!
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
    import re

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
    client, db, settings, make_source_problem, override_fake_provider
):
    settings.PACK_ADMIN_PASSPHRASE = "officers-only"
    # Only 2 eligible problems exist -> preview(2) uses both, so Swap has no spare problem!
    make_source_problem(external_id="cf:1410A", raw_difficulty=1400, normalized_difficulty=1400)
    make_source_problem(external_id="cf:1410B", raw_difficulty=1400, normalized_difficulty=1400)
    override_fake_provider(FakeLLMProvider())

    preview = client.post(
        "/api/packs/preview",
        {"band": "all", "platform": "both", "count": "2", "title": "Two Only"},
        HTTP_X_PACK_PASSPHRASE="officers-only",
    )
    assert preview.status_code == 200
    import re

    pub_html = preview.content.decode("utf-8").split('id="pack-publish-form"', 1)[1]
    ids = re.findall(r'name="puzzle_ids"\s+value="([a-z0-9]{8})"', pub_html)
    assert len(ids) == 2

    swap_resp = client.post(
        "/api/packs/swap",
        {
            "title": "Two Only",
            "slot_index": "0",
            "band": "all",
            "platform": "both",
            "puzzle_ids": ids,
        },
        HTTP_X_PACK_PASSPHRASE="officers-only",
    )
    assert swap_resp.status_code == 200
    html = swap_resp.content.decode("utf-8")
    # Must show swap error banner AND preserve the existing preview + publish form!
    assert "Swap failed" in html
    assert 'id="pack-publish-form"' in html
    for pid in ids:
        assert f'value="{pid}"' in html


def test_frontend_js_pins_htmx_parameters_before_swap_hint_sync_and_clamped_elo():
    from pathlib import Path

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
    assert "filter-topic" in js


def test_pwa_manifest_and_service_worker_served_with_correct_content_types(client):
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert "manifest+json" in manifest["Content-Type"]
    parsed = json.loads(manifest.content.decode("utf-8"))
    assert parsed["display"] == "standalone"

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert "javascript" in sw["Content-Type"]
