from __future__ import annotations

from trainer.ai.prompts import build_coach_prompts, build_puzzle_generator_prompts
from trainer.ai.provider import LLMProvider
from trainer.ai.schemas import CoachReplySchema, GeneratedPuzzleSchema
from trainer.models import Puzzle, SourceProblem


def generate_puzzle_from_source(
    source: SourceProblem, provider: LLMProvider
) -> GeneratedPuzzleSchema:
    system_instruction, user_prompt = build_puzzle_generator_prompts(source)
    return provider.generate_structured(
        prompt=user_prompt,
        system_instruction=system_instruction,
        response_model=GeneratedPuzzleSchema,
    )


def evaluate_coaching_turn(
    puzzle: Puzzle,
    history: list[dict[str, str]],
    user_answer: str,
    attempt_number: int,
    provider: LLMProvider,
) -> CoachReplySchema:
    system_instruction, user_prompt = build_coach_prompts(
        puzzle=puzzle,
        history=history,
        user_answer=user_answer,
        attempt_number=attempt_number,
    )
    return provider.generate_structured(
        prompt=user_prompt,
        system_instruction=system_instruction,
        response_model=CoachReplySchema,
    )
