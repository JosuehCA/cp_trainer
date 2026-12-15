from __future__ import annotations

import json

from trainer.config import ALLOWED_TOPICS, MAX_ATTEMPTS
from trainer.models import Puzzle, SourceProblem


def _format_samples_for_prompt(sample_tests: list[dict[str, str]] | None) -> str:
    if not sample_tests:
        return "(none)"
    blocks: list[str] = []
    for idx, sample in enumerate(sample_tests[:3], start=1):
        inp = str(sample.get("input", ""))[:500]
        out = str(sample.get("output", ""))[:300]
        blocks.append(f"Sample {idx}:\nInput:\n{inp}\nOutput:\n{out}")
    return "\n\n".join(blocks)


def build_puzzle_generator_prompts(source: SourceProblem) -> tuple[str, str]:
    allowed_topics_str = ", ".join(ALLOWED_TOPICS)
    system_instruction = (
        "You are an expert competitive programming problem curator creating 1-3 minute phone-friendly conceptual "
        "problem-solving puzzles (NO code snippets anywhere).\n"
        "Rules:\n"
        "1. Do NOT output code snippets or spoil the algorithm/data structure in the brief or io_format. The player "
        "sees ONLY your distilled brief, io_format, and the official contest sample test cases.\n"
        "2. brief must be 2-4 crisp plain-text sentences preserving the concrete problem premise/context (e.g., "
        "N cakes, party starts at X, cities/roads) plus exact key variable bounds and time limit—"
        "never a hollow abstract formula, never multi-paragraph contest lore, and NEVER prescribe a required Big-O "
        "complexity (like 'in O(1) time' or 'in O(n log n) time') in the brief; state only the variable bounds and time limit.\n"
        "   TEST-CASE CONSTRAINT RULE: If the original problem has multiple test cases (e.g. t or T test cases), "
        "you MUST explicitly state the test-case constraint in brief (including any sum-of-N bound such as "
        "'t <= 10^4 test cases, sum of n <= 2*10^5' or 't <= 1000 test cases' if independent). "
        "If the original problem has only a single test case, do NOT mention test cases at all. "
        "Write constraints in plain text (e.g., n <= 10^5), never raw LaTeX ($...$ or \\le).\n"
        "3. io_format must be 1-2 crisp plain-text lines explaining what each line of the official sample Input and "
        "Output represents so the player can read the sample test cases immediately without the full statement "
        "(e.g., 'Input: n, then n integers s_1..s_n.\\nOutput: minimum number of taxis.'). No raw LaTeX.\n"
        "4. Ground your hints, takeaway, and rubric strictly in the provided reference editorial or accepted solution "
        "so there are zero hallucinated observations or wrong edge cases.\n"
        "5. Provide exactly 2 progressive hints: Hint 1 nudges the key observation/direction without spoiling the "
        "solution; Hint 2 gives the core structural clue without giving away the complete walkthrough.\n"
        "6. takeaway must be 3-5 concise plain-text sentences explaining the full conceptual solution idea "
        "(core observation, step-by-step algorithm, important edge cases, and time/space complexity)—NO C++ boilerplate.\n"
        f"7. Choose 1-3 topics strictly from this allowed list: {allowed_topics_str}.\n"
        "8. In rubric.required_complexity, state the SLOWEST asymptotic complexity that still passes the real C++ time "
        "limit (~10^8 ops/sec) — NEVER claim 'O(1) required' or 'O(log n) required' when O(n) easily passes "
        "(e.g., for single-test n <= 10^5 in 2s, write 'O(n) or better passes (~10^5 ops); optimal is O(1)'). "
        "List valid passing alternative approaches (including slower ones that still AC)."
    )

    samples_block = _format_samples_for_prompt(source.sample_tests)
    user_prompt = (
        f"Source Problem: {source.title} ({source.external_id})\n"
        f"Platform: {source.platform} | Difficulty: {source.platform_badge}\n"
        f"Existing Tags: {', '.join(source.topics) if source.topics else '(none — infer 1-3 from allowed list)'}\n\n"
        f"Original Statement:\n{source.statement[:4000]}\n\n"
        f"Constraints & I/O Format:\n{source.constraints_text[:1200] or '(see statement)'}\n\n"
        f"Official Sample Test Cases:\n{samples_block}\n\n"
        f"Reference Editorial / Accepted Solution:\n{source.reference_solution[:5000]}\n\n"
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
        "exact missing piece in 1-2 direct sentences (no patronizing filler); the app will reveal the solution idea next."
        if is_final
        else "NEVER reveal the final formula, full algorithm, or answer on this attempt if status is partial or incorrect. "
        "Instead, give 1-2 direct, peer-to-peer sentences stating ONLY the verified concrete counterexample "
        "(e.g. input -> what their logic produces vs optimal) or the exact missing step/complexity bottleneck."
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
    )

    history_block = (
        "\n".join(
            f"- Turn {idx + 1} Player: {turn.get('user', '')}\n  Coach: {turn.get('coach', '')}"
            for idx, turn in enumerate(history)
        )
        if history
        else "(none)"
    )

    samples_block = _format_samples_for_prompt(puzzle.source_problem.sample_tests)
    user_prompt = (
        f"Attempt {attempt_number} of {MAX_ATTEMPTS}\n\n"
        f"Problem Brief:\n{puzzle.brief}\n\n"
        f"I/O Format:\n{puzzle.io_format or '(see constraints)'}\n\n"
        f"Official Sample Test Cases:\n{samples_block}\n\n"
        f"Original Problem Constraints:\n{puzzle.source_problem.constraints_text[:1000] or '(see brief)'}\n\n"
        f"Private Grading Rubric:\n{json.dumps(puzzle.rubric, ensure_ascii=False)}\n\n"
        f"Reference Solution Context:\n{puzzle.source_problem.reference_solution[:2500]}\n\n"
        f"Prior Turns:\n{history_block}\n\n"
        f"Latest Player Answer:\n{user_answer}\n\n"
        "Evaluate the latest player answer as structured JSON."
    )
    return system_instruction, user_prompt
