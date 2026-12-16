from __future__ import annotations

from django.conf import settings

from trainer.ai.prompts import (
    build_coach_prompts,
    build_hints_prompts,
    build_takeaway_prompts,
)
from trainer.ai.provider import LLMProvider
from trainer.ai.schemas import (
    CoachReplySchema,
    CoachReplyWithTakeawaySchema,
    HintsSchema,
    TakeawaySchema,
)
from trainer.config import DEFAULT_REASONING_EFFORT_COACH, DEFAULT_REASONING_EFFORT_LAZY
from trainer.models import Puzzle, SourceProblem


def generate_hints_from_source(
    source: SourceProblem,
    provider: LLMProvider,
    *,
    reasoning_effort: str | None = None,
) -> HintsSchema:
    effort = reasoning_effort or getattr(
        settings, "OPENAI_REASONING_EFFORT_LAZY", DEFAULT_REASONING_EFFORT_LAZY
    )
    system_instruction, user_prompt = build_hints_prompts(source)
    return provider.generate_structured(
        prompt=user_prompt,
        system_instruction=system_instruction,
        response_model=HintsSchema,
        reasoning_effort=effort,
    )


def generate_takeaway_from_source(
    source: SourceProblem,
    provider: LLMProvider,
    *,
    reasoning_effort: str | None = None,
) -> TakeawaySchema:
    effort = reasoning_effort or getattr(
        settings, "OPENAI_REASONING_EFFORT_LAZY", DEFAULT_REASONING_EFFORT_LAZY
    )
    system_instruction, user_prompt = build_takeaway_prompts(source)
    return provider.generate_structured(
        prompt=user_prompt,
        system_instruction=system_instruction,
        response_model=TakeawaySchema,
        reasoning_effort=effort,
    )


def evaluate_coaching_turn(
    puzzle: Puzzle,
    history: list[dict[str, str]],
    user_answer: str,
    attempt_number: int,
    provider: LLMProvider,
    *,
    include_takeaway: bool = False,
    reasoning_effort: str | None = None,
) -> CoachReplySchema:
    effort = reasoning_effort or getattr(
        settings, "OPENAI_REASONING_EFFORT_COACH", DEFAULT_REASONING_EFFORT_COACH
    )
    system_instruction, user_prompt = build_coach_prompts(
        puzzle=puzzle,
        history=history,
        user_answer=user_answer,
        attempt_number=attempt_number,
        include_takeaway=include_takeaway,
    )
    schema: type[CoachReplySchema] = (
        CoachReplyWithTakeawaySchema if include_takeaway else CoachReplySchema
    )
    return provider.generate_structured(
        prompt=user_prompt,
        system_instruction=system_instruction,
        response_model=schema,
        reasoning_effort=effort,
    )
