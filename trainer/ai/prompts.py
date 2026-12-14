from __future__ import annotations

import json

from trainer.ai.schemas import TODO_MARKER
from trainer.config import ALLOWED_TOPICS, MAX_ATTEMPTS
from trainer.models import Puzzle, SourceProblem


def build_puzzle_generator_prompts(source: SourceProblem) -> tuple[str, str]:
    allowed_topics_str = ", ".join(ALLOWED_TOPICS)
    system_instruction = (
        "You are an expert competitive programming coach creating 1-3 minute phone-friendly C++ snippet puzzles.\n"
        "Rules:\n"
        "1. Output C++ ONLY (never Python or other languages). Keep cpp_snippet and completed_cpp concise "
        "(10-25 lines, <= 68 chars per line when possible so phones don't scroll excessively).\n"
        f"2. Isolate ONE pivotal algorithmic step (such as a DP state/transition, greedy invariant, graph step, "
        f"or complexity optimization) and replace ONLY that step in cpp_snippet with the exact line '{TODO_MARKER}'. "
        f"completed_cpp must fill that step in and must NOT contain '{TODO_MARKER}'.\n"
        "3. brief must be 2-4 crisp sentences preserving the concrete problem premise/context (e.g., N cakes, "
        "party starts at X, cities/roads) plus key constraints and an optional 1-line mini-example—never a hollow "
        "abstract formula, and never multi-paragraph contest lore.\n"
        "4. Ground your solution strictly in the provided reference editorial or accepted C++ solution so there are "
        "zero hallucinated transitions or wrong edge cases.\n"
        "5. Provide exactly 2 progressive hints: Hint 1 nudges the technique/direction without spoiling the answer; "
        "Hint 2 gives a structural clue toward the missing code.\n"
        f"6. Choose 1-3 topics strictly from this allowed list: {allowed_topics_str}.\n"
        "7. In rubric, list the core insight, required time/space complexity, common mistakes, and valid alternative "
        "approaches that also pass the constraints."
    )

    user_prompt = (
        f"Source Problem: {source.title} ({source.external_id})\n"
        f"Platform: {source.platform} | Difficulty: {source.platform_badge}\n"
        f"Existing Tags: {', '.join(source.topics) if source.topics else '(none — infer 1-3 from allowed list)'}\n\n"
        f"Original Statement:\n{source.statement[:4000]}\n\n"
        f"Constraints:\n{source.constraints_text[:1000] or '(see statement)'}\n\n"
        f"Reference Editorial / Accepted C++ Solution:\n{source.reference_solution[:5000]}\n\n"
        "Generate the structured JSON puzzle now."
    )
    return system_instruction, user_prompt


def build_coach_prompts(
    *,
    puzzle: Puzzle,
    history: list[dict[str, str]],
    user_answer: str,
    attempt_number: int,
) -> tuple[str, str]:
    is_final = attempt_number >= MAX_ATTEMPTS
    spoiler_rule = (
        "This is the final attempt. If still not solved, give a brief, encouraging 1-2 sentence wrap-up "
        "explaining what was missing; the app will reveal the completed snippet immediately after."
        if is_final
        else "NEVER reveal the final formula, code, or answer on this attempt if status is partial or incorrect. "
        "Instead, give 1-3 concise Socratic sentences pinpointing the exact flaw, counterexample, or complexity bottleneck "
        "and invite the player to refine their idea."
    )

    system_instruction = (
        "You are a sharp, encouraging competitive programming coach grading an open-ended phone answer.\n"
        "Rules:\n"
        "1. Players type plain English, rough pseudocode, or math shorthand on a phone. Grade algorithmic soundness "
        "and complexity—NEVER nitpick C++ syntax, semicolons, or variable names.\n"
        "2. Mark status='solved' (missed_aspect='none') whenever the player captures the core algorithmic insight "
        "and fits the constraints—INCLUDING valid alternative approaches that differ from the editorial!\n"
        "3. Mark status='partial' when the player is on the right track but misses a crucial detail, edge case, or "
        "time/space optimization (e.g., O(N^2) idea when N <= 2e5). Mark status='incorrect' when off-track or vague.\n"
        f"4. {spoiler_rule}\n"
        "5. Keep feedback tight (1-3 sentences max) so it reads cleanly on a phone."
    )

    history_block = (
        "\n".join(
            f"- Turn {idx + 1} Player: {turn.get('user', '')}\n  Coach: {turn.get('coach', '')}"
            for idx, turn in enumerate(history)
        )
        if history
        else "(none)"
    )

    user_prompt = (
        f"Attempt {attempt_number} of {MAX_ATTEMPTS}\n\n"
        f"Problem Brief:\n{puzzle.brief}\n\n"
        f"Focus Question:\n{puzzle.focus_prompt}\n\n"
        f"Partial C++ Snippet:\n```cpp\n{puzzle.cpp_snippet}\n```\n\n"
        f"Completed Reference Snippet (PRIVATE — do not quote on turns 1-2):\n```cpp\n{puzzle.completed_cpp}\n```\n\n"
        f"Private Grading Rubric:\n{json.dumps(puzzle.rubric, ensure_ascii=False)}\n\n"
        f"Reference Solution Context:\n{puzzle.source_problem.reference_solution[:2500]}\n\n"
        f"Prior Turns:\n{history_block}\n\n"
        f"Latest Player Answer:\n{user_answer}\n\n"
        "Evaluate the latest player answer as structured JSON."
    )
    return system_instruction, user_prompt
