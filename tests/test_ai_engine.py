from __future__ import annotations

import json
import logging
from types import SimpleNamespace

import pytest
from openai.lib._pydantic import to_strict_json_schema
from pydantic import ValidationError

from trainer.ai.prompts import (
    build_coach_prompts,
    build_hints_prompts,
    build_takeaway_prompts,
)
from trainer.ai.provider import (
    AIGenerationError,
    AIRateLimitError,
    FakeLLMProvider,
    OpenAIProvider,
)
from trainer.ai.schemas import (
    CoachReplySchema,
    CoachReplyWithTakeawaySchema,
    HintsSchema,
    TakeawaySchema,
)
from trainer.ai.tasks import (
    evaluate_coaching_turn,
    generate_hints_from_source,
    generate_takeaway_from_source,
)
from trainer.models import Puzzle


def test_coach_reply_schema_places_verification_trace_before_status():
    props = list(CoachReplySchema.model_json_schema()["properties"].keys())
    assert props.index("verification_trace") < props.index("status")


def test_hints_and_takeaway_schemas_enforce_constraints():
    hints = HintsSchema.model_validate({"hints": ["  nudge 1 ", " clue 2 "]})
    assert hints.hints == ["nudge 1", "clue 2"]

    with pytest.raises(ValidationError):
        HintsSchema.model_validate({"hints": ["only one"]})
    with pytest.raises(ValidationError):
        HintsSchema.model_validate({"hints": ["a", "b", "c"]})
    with pytest.raises(ValidationError):
        HintsSchema.model_validate({"hints": ["a", "   "]})

    tk = TakeawaySchema.model_validate(
        {
            "topics": ["DP", "binary search", "not_a_real_tag"],
            "takeaway": "  Use prefix DP with binary search in O(N log N).  ",
        }
    )
    assert tk.topics == ["binary search", "dp"]
    assert tk.takeaway == "Use prefix DP with binary search in O(N log N)."

    with pytest.raises(ValidationError):
        TakeawaySchema.model_validate({"topics": ["dp"], "takeaway": "   "})
    with pytest.raises(ValidationError):
        TakeawaySchema.model_validate({"topics": ["totally_bogus"], "takeaway": "Valid text."})


def test_coach_reply_with_takeaway_schema_validates_solved_and_partial():
    partial = CoachReplyWithTakeawaySchema.model_validate(
        {
            "verification_trace": "N=10^5, O(N^2) is 10^10 ops -> TLE.",
            "status": "partial",
            "missed_aspect": "complexity",
            "feedback": "Nested loops TLE for N=10^5.",
            "takeaway": "",
            "topics": [],
        }
    )
    assert partial.status == "partial"
    assert partial.takeaway == ""
    assert partial.topics == []

    solved = CoachReplyWithTakeawaySchema.model_validate(
        {
            "verification_trace": "VALID in O(N log N).",
            "status": "solved",
            "missed_aspect": "none",
            "feedback": "AC! Clean max-heap regret greedy.",
            "takeaway": "Take items greedily and pop the largest cost from a max-heap when over budget in O(N log N).",
            "topics": ["Greedy", "data structures", "fake_tag"],
        }
    )
    assert solved.topics == ["data structures", "greedy"]

    # Solved without takeaway -> ValidationError (triggers provider retry)
    with pytest.raises(ValidationError):
        CoachReplyWithTakeawaySchema.model_validate(
            {
                "status": "solved",
                "missed_aspect": "none",
                "feedback": "AC!",
                "takeaway": "   ",
                "topics": ["dp"],
            }
        )


def test_all_schemas_compile_to_openai_strict_json_schema():
    for schema_cls in (
        HintsSchema,
        TakeawaySchema,
        CoachReplySchema,
        CoachReplyWithTakeawaySchema,
    ):
        strict = to_strict_json_schema(schema_cls)
        assert strict["additionalProperties"] is False
        assert set(strict["required"]) == set(strict["properties"].keys())


def _make_usage(
    *,
    input_tokens: int = 300,
    cached_tokens: int = 128,
    output_tokens: int = 80,
    reasoning_tokens: int = 32,
):
    return SimpleNamespace(
        input_tokens=input_tokens,
        input_tokens_details=SimpleNamespace(cached_tokens=cached_tokens),
        output_tokens=output_tokens,
        output_tokens_details=SimpleNamespace(reasoning_tokens=reasoning_tokens),
        total_tokens=input_tokens + output_tokens,
    )


class _ScriptedResponsesClient:
    def __init__(self, outcomes):
        self._outcomes = list(outcomes)
        self.calls = []
        self.responses = self

    def parse(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self._outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        if isinstance(outcome, SimpleNamespace):
            return outcome
        return SimpleNamespace(output_parsed=outcome, output_text="", output=[], usage=_make_usage())


class _RateLimitException(Exception):
    status_code = 429


def test_openai_provider_uses_responses_parse_gpt_5_6_terra_store_false_reasoning_and_no_sampling_params():
    reply_obj = CoachReplySchema(
        verification_trace="VALID in O(N).",
        status="solved",
        missed_aspect="none",
        feedback="Spot on! Clean O(N) DP.",
    )
    hints_obj = HintsSchema(hints=["Hint one.", "Hint two."])
    client = _ScriptedResponsesClient([reply_obj, hints_obj])
    provider = OpenAIProvider(
        api_key="test-key",
        model="gpt-5.6-terra",
        default_reasoning_effort="medium",
        timeout=25.0,
        client=client,
    )

    got_reply = provider.generate_structured("coach prompt", "coach sys", CoachReplySchema)
    got_hints = provider.generate_structured(
        "hints prompt", "hints sys", HintsSchema, reasoning_effort="low"
    )

    assert got_reply.status == "solved"
    assert got_hints.hints == ["Hint one.", "Hint two."]
    assert len(client.calls) == 2

    coach_call, hints_call = client.calls
    assert coach_call["model"] == "gpt-5.6-terra"
    assert coach_call["instructions"] == "coach sys"
    assert coach_call["input"] == "coach prompt"
    assert coach_call["store"] is False
    assert coach_call["text_format"] is CoachReplySchema
    assert coach_call["reasoning"] == {"effort": "medium"}
    assert coach_call["timeout"] == 25.0

    assert hints_call["model"] == "gpt-5.6-terra"
    assert hints_call["store"] is False
    assert hints_call["text_format"] is HintsSchema
    assert hints_call["reasoning"] == {"effort": "low"}

    for call in client.calls:
        assert "temperature" not in call
        assert "top_p" not in call
        assert "top_logprobs" not in call


def test_openai_provider_logs_token_usage_at_info_level(caplog):
    reply_obj = CoachReplySchema(
        status="partial",
        feedback="Check N=2e5 complexity.",
        missed_aspect="complexity",
    )
    response = SimpleNamespace(
        output_parsed=reply_obj,
        output_text="",
        output=[],
        usage=_make_usage(
            input_tokens=420,
            cached_tokens=128,
            output_tokens=95,
            reasoning_tokens=40,
        ),
    )
    client = _ScriptedResponsesClient([response])
    provider = OpenAIProvider(api_key="test-key", model="gpt-5.6-terra", client=client)

    with caplog.at_level(logging.INFO, logger="trainer.ai.provider"):
        provider.generate_structured(
            "prompt", "sys", CoachReplySchema, reasoning_effort="medium"
        )

    assert any(
        "model=gpt-5.6-terra" in rec.message
        and "reasoning_effort=medium" in rec.message
        and "input_tokens=420" in rec.message
        and "cached_tokens=128" in rec.message
        and "output_tokens=95" in rec.message
        and "reasoning_tokens=40" in rec.message
        for rec in caplog.records
    )


def test_openai_provider_retries_once_on_validation_error_empty_or_refusal():
    valid_reply = CoachReplySchema(
        status="partial",
        feedback="Check how you handle duplicates.",
        missed_aspect="edge_case",
    )
    # 1. ValidationError on attempt 1 -> succeeds on attempt 2
    try:
        HintsSchema.model_validate({"hints": ["only one"]})
    except ValidationError as exc:
        val_err = exc

    client_val = _ScriptedResponsesClient([val_err, valid_reply])
    provider_val = OpenAIProvider(api_key="test-key", client=client_val)
    res = provider_val.generate_structured("prompt", "sys", CoachReplySchema)
    assert res.status == "partial"
    assert len(client_val.calls) == 2
    assert "strict JSON schema validation" in client_val.calls[1]["input"]

    # 2. Empty output_parsed + empty output_text twice -> raises AIGenerationError after 2 attempts
    empty_resp = SimpleNamespace(output_parsed=None, output_text="", output=[], usage=_make_usage())
    client_empty = _ScriptedResponsesClient([empty_resp, empty_resp])
    provider_empty = OpenAIProvider(api_key="test-key", client=client_empty)
    with pytest.raises(AIGenerationError):
        provider_empty.generate_structured("prompt", "sys", CoachReplySchema)
    assert len(client_empty.calls) == 2

    # 3. Refusal on attempt 1 -> retries once and succeeds on attempt 2
    refusal_resp = SimpleNamespace(
        output_parsed=None,
        output_text="",
        output=[SimpleNamespace(content=[SimpleNamespace(type="refusal", refusal="policy")])],
        usage=_make_usage(),
    )
    client_ref = _ScriptedResponsesClient([refusal_resp, valid_reply])
    provider_ref = OpenAIProvider(api_key="test-key", client=client_ref)
    assert provider_ref.generate_structured("prompt", "sys", CoachReplySchema).status == "partial"
    assert len(client_ref.calls) == 2

    # 4. Raw output_text fallback when output_parsed is None
    raw_json_resp = SimpleNamespace(
        output_parsed=None,
        output_text=json.dumps(
            {"status": "solved", "feedback": "Clean O(N)!", "missed_aspect": "none"}
        ),
        output=[],
        usage=_make_usage(),
    )
    client_raw = _ScriptedResponsesClient([raw_json_resp])
    provider_raw = OpenAIProvider(api_key="test-key", client=client_raw)
    assert provider_raw.generate_structured("prompt", "sys", CoachReplySchema).status == "solved"


def test_openai_provider_wraps_rate_limit_without_retry_and_missing_api_key():
    client_429 = _ScriptedResponsesClient([_RateLimitException("429 too many requests")])
    provider_429 = OpenAIProvider(api_key="test-key", client=client_429)
    with pytest.raises(AIRateLimitError):
        provider_429.generate_structured("prompt", "sys", CoachReplySchema)
    assert len(client_429.calls) == 1

    client_err = _ScriptedResponsesClient([RuntimeError("connection reset")])
    provider_err = OpenAIProvider(api_key="test-key", client=client_err)
    with pytest.raises(AIGenerationError):
        provider_err.generate_structured("prompt", "sys", CoachReplySchema)
    assert len(client_err.calls) == 1

    provider_no_key = OpenAIProvider(api_key="")
    with pytest.raises(AIGenerationError, match="OPENAI_API_KEY"):
        provider_no_key.generate_structured("prompt", "sys", CoachReplySchema)


def test_openai_provider_forwards_optional_base_url_and_timeout(monkeypatch):
    captured = []

    def _fake_openai(**kwargs):
        captured.append(kwargs)
        return _ScriptedResponsesClient([])

    monkeypatch.setattr("openai.OpenAI", _fake_openai)

    p_default = OpenAIProvider(api_key="k1", timeout=22.0)
    p_default._get_client()
    assert captured[0] == {"api_key": "k1", "timeout": 22.0, "max_retries": 1}

    p_custom = OpenAIProvider(
        api_key="k2",
        base_url="https://proxy.example.com/v1",
        timeout=30.0,
    )
    p_custom._get_client()
    assert captured[1] == {
        "api_key": "k2",
        "base_url": "https://proxy.example.com/v1",
        "timeout": 30.0,
        "max_retries": 1,
    }


def test_openai_provider_enforces_concurrency_semaphore():
    import threading

    active = 0
    peak = 0
    lock = threading.Lock()
    entered = threading.Event()
    release = threading.Event()

    class _BlockingResponsesClient:
        def __init__(self):
            self.responses = self

        def parse(self, **kwargs):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            entered.set()
            release.wait(timeout=2.0)
            with lock:
                active -= 1
            return SimpleNamespace(
                output_parsed=CoachReplySchema(
                    status="solved", feedback="OK", missed_aspect="none"
                ),
                output_text="",
                output=[],
                usage=_make_usage(),
            )

    provider = OpenAIProvider(
        api_key="test-key",
        max_concurrency=1,
        client=_BlockingResponsesClient(),
    )
    results = []

    def _worker():
        results.append(provider.generate_structured("p", "s", CoachReplySchema))

    t1 = threading.Thread(target=_worker)
    t2 = threading.Thread(target=_worker)
    t1.start()
    assert entered.wait(timeout=1.0)
    t2.start()
    release.set()
    t1.join(timeout=2.0)
    t2.join(timeout=2.0)

    assert len(results) == 2
    assert peak == 1


def test_prompts_ground_lazy_hints_takeaway_and_single_call_coach(db, make_source_problem):
    src = make_source_problem(
        statement=(
            "There are N cakes and a party starts at time X. "
            "Cat B won't return to skipped spot x.\n\n"
            "![diagram](https://espresso.codeforces.com/abc123.png)"
        ),
        reference_solution="Editorial: use regret greedy with a max-heap.",
    )
    sys_h, user_h = build_hints_prompts(src)
    assert "do not rewrite the statement" in sys_h.lower()
    assert "regret greedy" in user_h
    assert "Sample 1:" in user_h
    assert "espresso.codeforces.com" not in user_h
    assert "[diagram]" in user_h

    sys_t, user_t = build_takeaway_prompts(src)
    assert "3-5 concise sentences" in sys_t
    assert "regret greedy" in user_t

    lazy_puzzle = Puzzle.objects.create(
        source_problem=src,
        prompt_version="v4",
        brief=src.title,
    )
    sys_coach, user_coach = build_coach_prompts(
        puzzle=lazy_puzzle,
        history=[{"user": "Sort by size", "coach": "What if later cakes are cheaper?"}],
        user_answer="Use a max heap to pop the priciest cake when over budget",
        attempt_number=2,
        include_takeaway=True,
    )
    assert "different approach" in sys_coach.lower() or "any complete" in sys_coach.lower()
    assert "counterexample" in sys_coach.lower()
    assert "never reveal" in sys_coach.lower()
    assert "10^8" in sys_coach
    assert "sub-optimal" in sys_coach.lower()
    assert "if status == 'solved'" in sys_coach.lower()
    assert "Private Grading Rubric" not in user_coach
    assert "won't return to skipped spot x" in user_coach
    assert "espresso.codeforces.com" not in user_coach
    assert "[diagram]" in user_coach
    assert "regret greedy" in user_coach
    assert "Sample 1:" in user_coach
    assert "Attempt 2 of 3" in user_coach


def test_tasks_pass_configured_reasoning_efforts_with_fake_provider(
    db, make_source_problem, settings
):
    settings.OPENAI_REASONING_EFFORT_LAZY = "low"
    settings.OPENAI_REASONING_EFFORT_COACH = "medium"

    src = make_source_problem()
    fake = FakeLLMProvider(
        coach_factory=lambda *_: CoachReplySchema(
            status="solved", feedback="Nailed it!", missed_aspect="none"
        ),
    )

    hints = generate_hints_from_source(src, fake)
    assert len(hints.hints) == 2
    assert fake.calls[-1][0] is HintsSchema
    assert fake.calls[-1][2] == "low"

    takeaway = generate_takeaway_from_source(src, fake)
    assert takeaway.takeaway
    assert fake.calls[-1][0] is TakeawaySchema
    assert fake.calls[-1][2] == "low"

    puzzle = Puzzle.objects.create(source_problem=src, prompt_version="v4", brief=src.title)
    reply = evaluate_coaching_turn(
        puzzle, [], "max heap regret greedy", 1, fake, include_takeaway=True
    )
    assert reply.status == "solved"
    assert isinstance(reply, CoachReplyWithTakeawaySchema)
    assert reply.takeaway
    assert fake.calls[-1][0] is CoachReplyWithTakeawaySchema
    assert fake.calls[-1][2] == "medium"
