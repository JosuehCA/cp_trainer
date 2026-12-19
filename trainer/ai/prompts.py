from __future__ import annotations

import json
import re

from trainer.config import ALLOWED_TOPICS, MAX_ATTEMPTS
from trainer.models import Puzzle, SourceProblem

_MD_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)\s]+\)")


def _strip_images_for_prompt(text: str) -> str:
    return _MD_IMAGE_RE.sub("[diagram]", text or "")


def _format_samples_for_prompt(sample_tests: list[dict[str, str]] | None) -> str:
    if not sample_tests:
        return "(none)"
    blocks: list[str] = []
    for idx, sample in enumerate(sample_tests[:3], start=1):
        inp = str(sample.get("input", ""))[:500]
        out = str(sample.get("output", ""))[:300]
        blocks.append(f"Sample {idx}:\nInput:\n{inp}\nOutput:\n{out}")
    return "\n\n".join(blocks)


def _format_source_context(source: SourceProblem) -> str:
    samples_block = _format_samples_for_prompt(source.sample_tests)
    return (
        f"Source Problem: {source.title} ({source.external_id})\n"
        f"Platform: {source.platform} | Difficulty: {source.platform_badge}\n"
        f"Existing Tags: {', '.join(source.topics) if source.topics else '(none)'}\n\n"
        f"Official Statement:\n{_strip_images_for_prompt(source.statement)[:4500]}\n\n"
        f"Input/Output & Constraints:\n{source.constraints_text[:1500] or '(see statement)'}\n\n"
        f"Official Sample Test Cases:\n{samples_block}\n\n"
        f"Reference Editorial / Accepted Solution:\n{source.reference_solution[:5000]}"
    )


def build_hints_prompts(source: SourceProblem) -> tuple[str, str]:
    system_instruction = (
        "You are an expert competitive programming coach writing 2 progressive hints for a real contest problem.\n"
        "The player ALREADY sees the verbatim official problem statement, Input/Output specification, constraints, "
        "and sample test cases—do NOT rewrite the statement and do NOT output C++ code.\n"
        "Rules:\n"
        "1. Ground both hints strictly in the provided reference editorial or accepted solution so there are zero "
        "hallucinated observations or wrong edge cases.\n"
        "2. Return exactly 2 progressive hints:\n"
        "   - Hint 1 (index 0): nudge the key observation or algorithmic direction without spoiling the solution.\n"
        "   - Hint 2 (index 1): give the core structural clue without giving away the complete walkthrough or formula.\n"
        "3. Keep each hint to 1-2 crisp sentences with math in clean plain text (e.g., O(n log n), n <= 10^5)."
    )
    user_prompt = (
        f"{_format_source_context(source)}\n\n"
        "Generate the structured JSON containing exactly 2 progressive hints now."
    )
    return system_instruction, user_prompt


def build_takeaway_prompts(source: SourceProblem) -> tuple[str, str]:
    allowed_topics_str = ", ".join(ALLOWED_TOPICS)
    system_instruction = (
        "You are an expert competitive programming coach writing a concise conceptual solution walkthrough "
        "and official topic tags for a real contest problem.\n"
        "The player ALREADY sees the verbatim official problem statement, Input/Output specification, constraints, "
        "and sample test cases—do NOT rewrite the statement and do NOT output C++ code snippets.\n"
        "Rules:\n"
        "1. Ground your takeaway strictly in the provided reference editorial or accepted solution so there are zero "
        "hallucinated observations or wrong edge cases.\n"
        "2. takeaway must be 3-5 concise sentences explaining the full conceptual solution idea "
        "(core observation, step-by-step algorithm, important edge cases, and time/space complexity)—NO C++ boilerplate. "
        "Write math cleanly in plain text (e.g., O(n log n), n <= 10^5) rather than raw LaTeX.\n"
        f"3. Choose 1-3 topics strictly from this allowed list: {allowed_topics_str}."
    )
    user_prompt = (
        f"{_format_source_context(source)}\n\n"
        "Generate the structured JSON conceptual takeaway and 1-3 allowed topic tags now."
    )
    return system_instruction, user_prompt


def build_coach_prompts(
    *,
    puzzle: Puzzle,
    history: list[dict[str, str]],
    user_answer: str,
    attempt_number: int,
    include_takeaway: bool = False,
) -> tuple[str, str]:
    is_final = attempt_number >= MAX_ATTEMPTS
    spoiler_rule = (
        "This is the final attempt. If still genuinely wrong or incomplete, state the concrete counterexample or "
        "exact missing piece in 1-2 direct sentences (no patronizing filler); the app will reveal the solution idea next."
        if is_final
        else "NEVER reveal the final formula, full algorithm, or answer in feedback on this attempt if status is partial or incorrect. "
        "Instead, give 1-2 direct, peer-to-peer sentences stating ONLY the verified concrete counterexample "
        "(e.g. input -> what their logic produces vs optimal) or the exact missing step/complexity bottleneck."
    )

    takeaway_rule = ""
    if include_takeaway:
        allowed_topics_str = ", ".join(ALLOWED_TOPICS)
        if is_final:
            takeaway_rule = (
                "\n7. RESOLUTION TAKEAWAY & TAGS (REQUIRED ON FINAL ATTEMPT): Because this is the final attempt, "
                "you MUST ALSO populate takeaway (3-5 concise sentences giving the complete conceptual solution: "
                "key observation, step-by-step algorithm, important edge cases, and time/space complexity—NO C++ code, "
                "plain-text math like O(n log n)) and topics (1-3 tags strictly from: "
                f"{allowed_topics_str})."
            )
        else:
            takeaway_rule = (
                "\n7. CONDITIONAL RESOLUTION TAKEAWAY & TAGS: If status == 'solved', you MUST ALSO populate takeaway "
                "(3-5 concise sentences giving the complete conceptual solution: key observation, step-by-step algorithm, "
                "important edge cases, and time/space complexity—NO C++ code, plain-text math like O(n log n)) and "
                f"topics (1-3 tags strictly from: {allowed_topics_str}). "
                "If status is 'partial' or 'incorrect', set takeaway to '' and topics to [] (never spoil in feedback)."
            )

    system_instruction = (
        "You are a sharp, rigorous competitive programming judge and training partner—NOT a lecturing teacher.\n"
        "The goal is training pure problem solving, not forcing one textbook method. Follow these rules strictly:\n"
        "1. Accept plain English, rough pseudocode, or math shorthand. NEVER nitpick syntax, variable names, "
        "or minor phone-typing slips (e.g. writing '< 4' instead of '<= 4' when the intent is clearly packing up "
        "to capacity 4—if the algorithm is otherwise sound, mark status='solved' and mention the tiny boundary note in one clause).\n"
        "2. Mark status='solved' (missed_aspect='none') immediately whenever the player describes ANY complete "
        "algorithm for the problem that produces the right answer AND passes the problem's time/memory limits—"
        "EVEN IF it is sub-optimal or uses a completely different approach from the reference solution!\n"
        "3. STRICT REAL-OPERATIONS TLE RULE (DO NOT REJECT PASSING SUB-OPTIMAL SOLUTIONS): Never judge TLE by "
        "comparing against the reference solution's complexity! Compute the ACTUAL worst-case C++ operation count "
        "using ~10^8 operations per second in C++:\n"
        "   - Single test case with O(n) for n <= 10^5 is ~10^5 ops (~1 ms) -> PASSES EASILY -> MUST mark status='solved' "
        "(even if an O(1) or O(log n) formula exists!).\n"
        "   - Up to ~10^7-10^8 total operations in 1-2s passes in C++ -> mark status='solved'.\n"
        "   - ONLY mark TLE ('partial' or 'incorrect', missed_aspect='complexity') when worst-case operations genuinely exceed "
        "~2*10^8 per second (e.g., O(n^2) for n=10^5 -> 10^10 ops, or O(t*n) with t=10^4, n=10^5 and no sum-of-n bound).\n"
        "4. MANDATORY COUNTEREXAMPLE CHECK BEFORE REJECTING: Use verification_trace FIRST to trace the player's "
        "EXACT algorithm step-by-step on a small tricky input AND compute the numeric worst-case operation count. "
        "NEVER reject with vague claims. You may ONLY mark 'partial' or 'incorrect' if you write down an explicit "
        "failing counterexample input (player output vs optimal), a genuine >2*10^8 ops/sec TLE, or if the player "
        "gave almost no algorithm at all. Otherwise you MUST mark status='solved'!\n"
        f"5. {spoiler_rule}\n"
        "6. Tone: concise and peer-level (1-2 sentences max). On 'solved', confirm AC cleanly in 1 short sentence "
        "(if a faster asymptotic complexity exists, you may note it in 5 words without penalizing). Never say "
        "'Don't worry' or lecture."
        f"{takeaway_rule}"
    )

    history_block = (
        "\n".join(
            f"- Turn {idx + 1} Player: {turn.get('user', '')}\n  Coach: {turn.get('coach', '')}"
            for idx, turn in enumerate(history)
        )
        if history
        else "(none)"
    )

    src = puzzle.source_problem
    samples_block = _format_samples_for_prompt(src.sample_tests)
    rubric_section = (
        f"Private Grading Rubric:\n{json.dumps(puzzle.rubric, ensure_ascii=False)}\n\n"
        if puzzle.rubric
        else ""
    )
    existing_tags_section = (
        f"Existing Tags: {', '.join(src.topics) if src.topics else '(none)'}\n\n"
        if include_takeaway
        else ""
    )
    user_prompt = (
        f"Attempt {attempt_number} of {MAX_ATTEMPTS}\n\n"
        f"Official Problem Statement ({src.title}):\n{_strip_images_for_prompt(src.statement)[:4500]}\n\n"
        f"Input/Output & Constraints:\n{src.constraints_text[:1500] or '(see statement)'}\n\n"
        f"Official Sample Test Cases:\n{samples_block}\n\n"
        f"{existing_tags_section}"
        f"{rubric_section}"
        f"Reference Solution Context:\n{src.reference_solution[:5000]}\n\n"
        f"Prior Turns:\n{history_block}\n\n"
        f"Latest Player Answer:\n{user_answer}\n\n"
        "Evaluate the latest player answer as structured JSON."
    )
    return system_instruction, user_prompt
