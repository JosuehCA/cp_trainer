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
        "This is the final attempt. If still genuinely wrong or incomplete, state the concrete counterexample or "
        "exact missing piece in 1-2 direct sentences (no patronizing filler); the app will reveal the solution next."
        if is_final
        else "NEVER reveal the final formula, code, or answer on this attempt if status is partial or incorrect. "
        "Instead, give 1-2 direct, peer-to-peer sentences stating ONLY the verified concrete counterexample "
        "(e.g. input -> what their logic produces vs optimal) or the exact missing step/complexity bottleneck."
    )

    system_instruction = (
        "You are a sharp, rigorous competitive programming judge and training partner—NOT a lecturing teacher.\n"
        "The goal is training, not forcing one textbook method. Follow these rules strictly:\n"
        "1. Accept plain English, rough pseudocode, or math shorthand. NEVER nitpick syntax, variable names, "
        "or minor phone-typing slips (e.g. writing '< 4' instead of '<= 4' when the intent is clearly packing up "
        "to capacity 4—if the algorithm is otherwise sound, mark status='solved' and mention the tiny boundary note in one clause).\n"
        "2. The partial C++ snippet is only one framing of the solution. Mark status='solved' (missed_aspect='none') "
        "immediately whenever the player EITHER (a) correctly specifies the missing '// TODO - CODE HERE' logic OR "
        "(b) describes a complete alternative algorithm for the problem (such as sorting + greedy two-pointers in "
        "O(N log N) instead of O(N) frequency counting) that is mathematically correct and passes the constraints.\n"
        "3. MANDATORY COUNTEREXAMPLE CHECK BEFORE REJECTING: Use verification_trace FIRST to trace the player's "
        "EXACT algorithm step-by-step on a small tricky test input and verify time/space complexity. NEVER reject "
        "with vague claims like 'make sure it handles all combinations' or 'fails on complex packing'. You may ONLY "
        "mark 'partial' or 'incorrect' if you write down an explicit failing input (showing what the player's exact "
        "steps output vs the true optimal answer), an explicit TLE/MLE violation, or if the player gave almost no "
        "algorithm at all. Otherwise you MUST mark status='solved'!\n"
        "4. Mark status='partial' only when a genuine core piece is missing or a verified concrete counterexample/TLE "
        "breaks the approach. Mark status='incorrect' only when off-track or broken on a verified counterexample.\n"
        f"5. {spoiler_rule}\n"
        "6. Tone: concise and peer-level (1-2 sentences max). On 'solved', confirm AC cleanly in 1 short sentence "
        "without lecturing. Never say 'Don't worry' or tell the player to study the reference snippet."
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
