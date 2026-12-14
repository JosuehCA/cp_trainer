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
    assert "// TODO - CODE HERE" in html
    assert "dp[i - 2]" not in html
    assert "captures the skip-or-take choice" not in html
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
    assert "dp[i - 2]" not in html_t1
    assert "captures the skip-or-take choice" not in html_t1

    # Reveal unlocks completed_cpp, takeaway, and original URL (0 extra AI calls)
    calls_before = len(provider.calls)
    resp_rev = client.post(f"/api/puzzles/{puzzle_id}/reveal", {"blind_mode": "0"})
    assert resp_rev.status_code == 200
    html_rev = resp_rev.content.decode("utf-8")
    assert "dp[i - 2]" in html_rev
    assert "captures the skip-or-take choice" in html_rev
    assert "https://codeforces.com/problemset/problem/" in html_rev
    assert len(provider.calls) == calls_before


def test_blind_mode_hides_platform_and_rating_until_resolution(
    client, db, make_source_problem, override_fake_provider
):
    make_source_problem(external_id="cf:1750K", raw_difficulty=1750, normalized_difficulty=1750)
    override_fake_provider(FakeLLMProvider())

    resp = client.post(
        "/api/puzzles/next",
        {"mode": "practice", "band": "all", "platform": "codeforces", "blind_mode": "1"},
    )
    assert resp.status_code == 200
    html = resp.content.decode("utf-8")
    assert "Blind Mode" in html
    assert "CF 1750" not in html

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

    # Public Pack Runner opens with zero passphrase!
    runner = client.get(f"/pack/{pack_code}")
    assert runner.status_code == 200
    runner_html = runner.content.decode("utf-8")
    assert "Club Night" in runner_html
    assert "Puzzle 1 of 2" in runner_html
    assert "Blind Mode" in runner_html


def test_pwa_manifest_and_service_worker_served_with_correct_content_types(client):
    manifest = client.get("/manifest.webmanifest")
    assert manifest.status_code == 200
    assert "manifest+json" in manifest["Content-Type"]
    parsed = json.loads(manifest.content.decode("utf-8"))
    assert parsed["display"] == "standalone"

    sw = client.get("/sw.js")
    assert sw.status_code == 200
    assert "javascript" in sw["Content-Type"]
