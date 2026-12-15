from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from trainer.ai.prompts import build_coach_prompts, build_puzzle_generator_prompts
from trainer.ai.provider import (
    AIGenerationError,
    AIRateLimitError,
    FakeLLMProvider,
    GeminiProvider,
)
from trainer.ai.schemas import CoachReplySchema, GeneratedPuzzleSchema, PuzzleRubricSchema
from trainer.ai.tasks import evaluate_coaching_turn, generate_puzzle_from_source
from trainer.models import Puzzle


def _valid_puzzle_dict(**overrides):
    data = {
        "brief": "There are N cakes arriving at a party starting at time X. Pick the max number of cakes within budget B. Constraints: N <= 2e5, 2s.",
        "focus_prompt": "What greedy rule decides which cake to replace when budget is exceeded?",
        "topics": ["greedy", "data structures"],
        "cpp_snippet": "priority_queue<int> pq;\nfor (int c : cakes) {\n  // TODO - CODE HERE\n}\n",
        "completed_cpp": "priority_queue<int> pq;\nfor (int c : cakes) {\n  total += c; pq.push(c);\n  if (total > B) { total -= pq.top(); pq.pop(); }\n}\n",
        "hints": [
            "Think about greedily taking items and undoing the worst one when over budget.",
            "Track chosen cake costs in a max-heap so you can drop the most expensive one in O(log N).",
        ],
        "takeaway": "Taking every cake and popping the most expensive one whenever total exceeds B keeps the maximum count with minimum total cost in O(N log N).",
        "rubric": {
            "core_insight": "Use a max-heap (regret greedy) to swap out the largest cost when exceeding B.",
            "required_complexity": "O(N log N)",
            "common_mistakes": ["Sorting only by index without regret", "O(N^2) DP"],
            "valid_alternatives": ["Sort cakes ascending by cost and take prefix greedily"],
        },
    }
    data.update(overrides)
    return data


def test_coach_reply_schema_places_verification_trace_before_status():
    props = list(CoachReplySchema.model_json_schema()["properties"].keys())
    assert props.index("verification_trace") < props.index("status")


def test_generated_puzzle_schema_allows_empty_or_omitted_focus_prompt():
    from trainer.config import CURRENT_PROMPT_VERSION

    assert CURRENT_PROMPT_VERSION == "v2"
    parsed_empty = GeneratedPuzzleSchema.model_validate(_valid_puzzle_dict(focus_prompt=""))
    assert parsed_empty.focus_prompt == ""

    no_focus = _valid_puzzle_dict()
    no_focus.pop("focus_prompt")
    parsed_omitted = GeneratedPuzzleSchema.model_validate(no_focus)
    assert parsed_omitted.focus_prompt == ""


def test_generated_puzzle_schema_enforces_todo_marker_two_hints_and_allowed_topics():
    parsed = GeneratedPuzzleSchema.model_validate(
        _valid_puzzle_dict(topics=["DP", "binary search", "not_a_real_tag"])
    )
    assert parsed.topics == ["binary search", "dp"]

    # Missing "// TODO - CODE HERE" -> ValidationError
    with pytest.raises(ValidationError):
        GeneratedPuzzleSchema.model_validate(
            _valid_puzzle_dict(cpp_snippet="for (int x : a) { /* missing */ }")
        )

    # completed_cpp still containing "// TODO - CODE HERE" -> ValidationError
    with pytest.raises(ValidationError):
        GeneratedPuzzleSchema.model_validate(
            _valid_puzzle_dict(completed_cpp="for (int x : a) { // TODO - CODE HERE }")
        )

    # Wrong hint count (1 or 3) -> ValidationError
    with pytest.raises(ValidationError):
        GeneratedPuzzleSchema.model_validate(_valid_puzzle_dict(hints=["only one"]))
    with pytest.raises(ValidationError):
        GeneratedPuzzleSchema.model_validate(_valid_puzzle_dict(hints=["a", "b", "c"]))

    # Zero allowed topics -> ValidationError
    with pytest.raises(ValidationError):
        GeneratedPuzzleSchema.model_validate(_valid_puzzle_dict(topics=["totally_bogus"]))


class _ScriptedInteractionsClient:
    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls = []
        self.interactions = self

    def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return SimpleNamespace(output_text=outcome)


class _RateLimitException(Exception):
    status_code = 429


def test_gemini_provider_retries_once_on_malformed_json_then_succeeds():
    valid_reply = json.dumps(
        {
            "status": "partial",
            "feedback": "Good direction, but checking all pairs is O(N^2). How can you maintain the best prefix?",
            "missed_aspect": "complexity",
        }
    )
    client = _ScriptedInteractionsClient(["{not valid json", valid_reply])
    provider = GeminiProvider(
        api_key="test-key",
        primary_model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        client=client,
        sleep_fn=lambda _: None,
    )
    reply = provider.generate_structured("prompt", "sys", CoachReplySchema)
    assert reply.status == "partial"
    assert reply.missed_aspect == "complexity"
    assert len(client.calls) == 2


def test_malformed_or_missing_todo_marker_retries_once_then_raises():
    bad_puzzle = json.dumps(_valid_puzzle_dict(cpp_snippet="int main() {}"))
    client = _ScriptedInteractionsClient([bad_puzzle, bad_puzzle])
    provider = GeminiProvider(
        api_key="test-key",
        primary_model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        client=client,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(AIGenerationError):
        provider.generate_structured("prompt", "sys", GeneratedPuzzleSchema)
    assert len(client.calls) == 2


def test_gemini_provider_fails_over_from_38_flash_to_35_flash_lite_on_429():
    valid_reply = json.dumps(
        {
            "status": "solved",
            "feedback": "Spot on! Maintaining the max-heap gives O(N log N).",
            "missed_aspect": "none",
        }
    )
    client = _ScriptedInteractionsClient([_RateLimitException("429 quota exceeded"), valid_reply])
    provider = GeminiProvider(
        api_key="test-key",
        primary_model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        client=client,
        sleep_fn=lambda _: None,
    )
    reply = provider.generate_structured("prompt", "sys", CoachReplySchema)
    assert reply.status == "solved"
    assert [call["model"] for call in client.calls] == [
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
    ]
    for call in client.calls:
        assert call["store"] is False
        assert call["generation_config"] == {"thinking_level": "medium"}
        assert "temperature" not in call
        assert "top_p" not in call
        assert "top_k" not in call
        assert call["response_format"]["type"] == "text"
        assert call["response_format"]["mime_type"] == "application/json"


def test_gemini_provider_raises_rate_limit_error_when_both_models_429():
    client = _ScriptedInteractionsClient(
        [_RateLimitException("429"), _RateLimitException("429")]
    )
    provider = GeminiProvider(
        api_key="test-key",
        primary_model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        client=client,
        sleep_fn=lambda _: None,
    )
    with pytest.raises(AIRateLimitError):
        provider.generate_structured("prompt", "sys", CoachReplySchema)


class _ServerOverloadException(Exception):
    status_code = 503


class _TimeoutException(TimeoutError):
    pass


def test_gemini_provider_fails_over_on_timeout_and_503_high_demand():
    valid_reply = json.dumps(
        {
            "status": "solved",
            "feedback": "Clean O(N) idea!",
            "missed_aspect": "none",
        }
    )
    # 1. Failover on TimeoutError
    client_to = _ScriptedInteractionsClient([_TimeoutException("read timed out"), valid_reply])
    provider_to = GeminiProvider(
        api_key="test-key",
        primary_model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        client=client_to,
        sleep_fn=lambda _: None,
    )
    reply_to = provider_to.generate_structured("prompt", "sys", CoachReplySchema)
    assert reply_to.status == "solved"
    assert [c["model"] for c in client_to.calls] == ["gemini-3.8-flash", "gemini-3.5-flash-lite"]

    # 2. Failover on HTTP 503 high demand
    client_503 = _ScriptedInteractionsClient(
        [_ServerOverloadException("503 high demand"), valid_reply]
    )
    provider_503 = GeminiProvider(
        api_key="test-key",
        primary_model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        client=client_503,
        sleep_fn=lambda _: None,
    )
    reply_503 = provider_503.generate_structured("prompt", "sys", CoachReplySchema)
    assert reply_503.status == "solved"
    assert [c["model"] for c in client_503.calls] == ["gemini-3.8-flash", "gemini-3.5-flash-lite"]


def test_gemini_provider_cools_down_failing_primary_then_recovers():
    valid_reply = json.dumps(
        {"status": "partial", "feedback": "Check bounds.", "missed_aspect": "edge_case"}
    )
    now = {"t": 100.0}
    client = _ScriptedInteractionsClient(
        [
            _TimeoutException("read timed out"),  # call 1 primary fails
            valid_reply,  # call 1 fallback succeeds
            valid_reply,  # call 2 skips straight to fallback during cooldown
            valid_reply,  # call 3 after cooldown expires tries primary again
        ]
    )
    provider = GeminiProvider(
        api_key="test-key",
        primary_model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        primary_cooldown_seconds=60.0,
        client=client,
        sleep_fn=lambda _: None,
        clock=lambda: now["t"],
    )
    provider.generate_structured("p1", "s", CoachReplySchema)
    now["t"] += 10.0
    provider.generate_structured("p2", "s", CoachReplySchema)
    now["t"] += 61.0
    provider.generate_structured("p3", "s", CoachReplySchema)

    assert [c["model"] for c in client.calls] == [
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.5-flash-lite",
        "gemini-3.8-flash",
    ]


def test_gemini_provider_supports_comma_separated_fallback_chain():
    valid_reply = json.dumps(
        {"status": "solved", "feedback": "Nice!", "missed_aspect": "none"}
    )
    client = _ScriptedInteractionsClient(
        [
            _TimeoutException("read timed out"),
            _ServerOverloadException("503 high demand"),
            valid_reply,
        ]
    )
    provider = GeminiProvider(
        api_key="test-key",
        primary_model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite,gemini-3.1-flash-lite",
        client=client,
        sleep_fn=lambda _: None,
    )
    reply = provider.generate_structured("p", "s", CoachReplySchema)
    assert reply.status == "solved"
    assert [c["model"] for c in client.calls] == [
        "gemini-3.8-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
    ]


def test_gemini_provider_disables_sdk_internal_retries_on_client_creation(monkeypatch):
    captured = {}

    def _fake_client(**kwargs):
        captured.update(kwargs)
        return _ScriptedInteractionsClient([])

    monkeypatch.setattr("google.genai.Client", _fake_client)
    provider = GeminiProvider(api_key="dummy-key")
    provider._get_client()
    assert captured["http_options"]["retry_options"]["attempts"] == 1


def test_gemini_provider_passes_timeout_and_retries_on_empty_output():
    valid_reply = json.dumps(
        {
            "status": "solved",
            "feedback": "Clean O(N) transition!",
            "missed_aspect": "none",
        }
    )
    client = _ScriptedInteractionsClient(["", valid_reply])
    provider = GeminiProvider(
        api_key="test-key",
        primary_model="gemini-3.8-flash",
        fallback_model="gemini-3.5-flash-lite",
        timeout=27.5,
        client=client,
        sleep_fn=lambda _: None,
    )
    reply = provider.generate_structured("prompt", "sys", CoachReplySchema)
    assert reply.status == "solved"
    assert len(client.calls) == 2
    assert all(call["timeout"] == 27.5 for call in client.calls)


def test_prompts_require_grounded_brief_cpp_only_and_accept_valid_alternatives(
    db, make_source_problem
):
    src = make_source_problem(
        statement="There are N cakes and a party starts at time X.",
        reference_solution="Editorial: use regret greedy with a max-heap.",
    )
    sys_gen, user_gen = build_puzzle_generator_prompts(src)
    assert "// TODO - CODE HERE" in sys_gen
    assert "C++" in sys_gen
    assert "concrete" in sys_gen.lower() or "premise" in sys_gen.lower()
    assert "multiple test cases" in sys_gen.lower()
    assert "single test case" in sys_gen.lower()
    assert "never prescribe a required big-o" in sys_gen.lower()
    assert "regret greedy" in user_gen

    puzzle = Puzzle.objects.create(
        source_problem=src,
        prompt_version="v2",
        **_valid_puzzle_dict(),
    )
    sys_coach, user_coach = build_coach_prompts(
        puzzle=puzzle,
        history=[{"user": "Sort by size", "coach": "What if later cakes are cheaper?"}],
        user_answer="Use a max heap to pop the priciest cake when over budget",
        attempt_number=2,
    )
    assert "alternative" in sys_coach.lower()
    assert "counterexample" in sys_coach.lower()
    assert "do not reveal" in sys_coach.lower() or "never reveal" in sys_coach.lower()
    assert "snippet is only one" in sys_coach.lower() or "complete alternative" in sys_coach.lower()
    assert "10^8" in sys_coach
    assert "not optimal" in sys_coach.lower() or "sub-optimal" in sys_coach.lower()
    assert "regret greedy" in user_coach
    assert "Attempt 2 of 3" in user_coach


def test_tasks_round_trip_with_fake_provider(db, make_source_problem):
    src = make_source_problem()
    fake = FakeLLMProvider(
        puzzle_factory=lambda s: GeneratedPuzzleSchema.model_validate(_valid_puzzle_dict()),
        coach_factory=lambda *_: CoachReplySchema(
            status="solved", feedback="Nailed it!", missed_aspect="none"
        ),
    )
    generated = generate_puzzle_from_source(src, fake)
    assert "// TODO - CODE HERE" in generated.cpp_snippet

    puzzle = Puzzle.objects.create(
        source_problem=src,
        prompt_version="v1",
        brief=generated.brief,
        focus_prompt=generated.focus_prompt,
        cpp_snippet=generated.cpp_snippet,
        completed_cpp=generated.completed_cpp,
        hints=generated.hints,
        takeaway=generated.takeaway,
        rubric=generated.rubric.model_dump(),
        topics=generated.topics,
    )
    reply = evaluate_coaching_turn(puzzle, [], "max heap regret greedy", 1, fake)
    assert reply.status == "solved"
