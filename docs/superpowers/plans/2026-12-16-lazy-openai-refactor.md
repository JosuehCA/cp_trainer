# CP Trainer: 0-AI-Call Lazy Puzzles & OpenAI (`gpt-5.6-terra`) Refactor Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Refactor CP Trainer so puzzle opening/pack building uses **0 AI calls** with lazy per-puzzle hint/takeaway caching, and replace `GeminiProvider` (`google-genai`) with `OpenAIProvider` (`openai` Responses API running `gpt-5.6-terra` exclusively).

**Architecture:** `draw_puzzle`, `get_public_puzzle`, `preview_pack`, and `swap_pack_slot` persist/serve `Puzzle` rows immediately from verbatim `SourceProblem` DB fields (`hints=[]`, `takeaway=""`, `rubric={}`) with zero AI calls and no background prefetch. `OpenAIProvider` implements `LLMProvider` using `client.responses.parse(..., store=False, text_format=..., reasoning={"effort": ...})` with per-task reasoning effort (`low` for lazy hints/takeaways, `medium` for coaching), `INFO`-level token usage logging, concurrency semaphore, and 1 automatic schema retry. Resolving coaching turns (`solved` or Attempt 3) return `takeaway` + `topics` in the **same single LLM call** (`CoachReplyWithTakeawaySchema`) so Submit never triggers two sequential calls.

**Tech Stack:** Python 3.12+, Django 5.x, `openai >= 1.90.0`, Pydantic v2, WhiteNoise, Gunicorn, HTMX, KaTeX, `pytest` + `pytest-django`.

**Spec:** [2026-12-07-cp-trainer-design.md](../specs/2026-12-07-cp-trainer-design.md)

---

## Global Constraints

- Drawing or opening a puzzle (`POST /api/puzzles/next`, `GET /p/<id>`, `POST /api/packs/preview`, `POST /api/packs/swap`) makes **0 AI calls**.
- Turn 1 Submit makes **1 single LLM call** (evaluating directly against `SourceProblem.statement` and `SourceProblem.reference_solution`, never two sequential calls).
- Hints are generated and cached lazily on the first Hint tap (`low` effort); Hint 2 and all subsequent visitors serve from DB with **0 AI calls**.
- Solution takeaway (plus untagged AtCoder `SourceProblem.topics` backfill) is generated and cached lazily on Reveal (`low` effort) or piggybacked on the resolving Submit turn (`solved` or Attempt 3); all subsequent visitors serve from DB with **0 AI calls**.
- Background prefetch (`POST /api/puzzles/prefetch` and client trigger in `app.js`) is removed.
- OpenAI Responses API uses `client.responses.parse(..., store=False, text_format=response_model, reasoning={"effort": reasoning_effort})` with `OPENAI_MODEL` defaulting to `"gpt-5.6-terra"` and optional `OPENAI_BASE_URL`; never passes `temperature`, `top_p`, or `top_logprobs` when reasoning effort is not `"none"`.
- Every OpenAI call logs token usage at `INFO` level (`model`, `reasoning_effort`, `input_tokens`, `cached_tokens`, `output_tokens`, `reasoning_tokens`).
- Preserve all invariants: no solution/takeaway leakage before resolution, Blind mode isolation, preserving the player's typed draft on AI error/429, and 100% offline pytest execution via `FakeLLMProvider`.

## Review Focus

1. **Cached hints/reveals still work at daily AI budget cap or client rate limit:** Views only invoke `check_ai_request_allowed` when the requested hint/takeaway is not yet cached in DB.
2. **OpenAI strict JSON schema compatibility:** Every Pydantic schema (`HintsSchema`, `TakeawaySchema`, `CoachReplySchema`, `CoachReplyWithTakeawaySchema`) must compile cleanly via `openai.lib._pydantic.to_strict_json_schema`.
3. **Turn 1 Solve on uncached AtCoder puzzle = 1 single LLM call:** Returns `ResolutionDTO` with non-empty `takeaway`, caches `puzzle.takeaway`, backfills `SourceProblem.topics`, and subsequent `reveal_puzzle` makes 0 calls.
4. **Error/429 on uncached Hint or Reveal preserves player draft and composer state:** Returns warning banner without incrementing hint count or mounting a false `ResolutionCard`.
5. **INFO token usage logging actually emits in Django:** `config/settings.py` configures the `"trainer"` logger at `INFO` level so runtime cost logs appear in `runserver`, Gunicorn, and Cloud Run.

---

## Tasks

### Task 1: Dependencies, Settings, Config & Model Defaults
- **Files:** `pyproject.toml`, `.env.example`, `render.yaml`, `README.md`, `config/settings.py`, `trainer/config.py`, `trainer/models.py`, `trainer/migrations/0003_lazy_puzzle_defaults.py`
- Replace `google-genai` with `openai>=1.90.0`; replace `GEMINI_*` settings/env vars with `OPENAI_API_KEY`, `OPENAI_MODEL` (`"gpt-5.6-terra"`), `OPENAI_BASE_URL`, `OPENAI_REASONING_EFFORT_LAZY` (`"low"`), `OPENAI_REASONING_EFFORT_COACH` (`"medium"`).
- Add `LOGGING` config for `"trainer"` at `INFO` level.
- Set `blank=True, default=""` on `Puzzle.takeaway` and `blank=True` on `Puzzle.hints` / `Puzzle.rubric` via migration `0003_lazy_puzzle_defaults`.

### Task 2: OpenAIProvider & Lazy AI Schemas/Prompts/Tasks (`trainer/ai/`)
- **Files:** `trainer/ai/schemas.py`, `trainer/ai/prompts.py`, `trainer/ai/provider.py`, `trainer/ai/tasks.py`, `trainer/ai/__init__.py`, `tests/test_ai_engine.py`
- Implement `HintsSchema`, `TakeawaySchema`, `CoachReplySchema`, `CoachReplyWithTakeawaySchema`.
- Implement `OpenAIProvider` (`client.responses.parse`, `store=False`, `reasoning={"effort": effort}`, no sampling params, concurrency semaphore, 1 schema retry, `INFO` token usage logging, `AIRateLimitError` / `AIGenerationError` wrapping) and updated `FakeLLMProvider`.
- Implement `generate_hints_from_source` (`low`), `generate_takeaway_from_source` (`low`), and `evaluate_coaching_turn` (`medium`, optional `include_takeaway=True`).

### Task 3: 0-AI-Call Draw & Lazy Hint/Takeaway Caching (`trainer/services.py`)
- **Files:** `trainer/services.py`, `trainer/problem_bank.py`, `tests/test_services.py`
- Refactor `draw_puzzle`, `preview_pack`, `swap_pack_slot` to drop `provider` and persist/return `Puzzle` rows directly from DB (0 AI calls).
- Add `has_cached_hint`, `has_cached_takeaway`, lazy `get_hint(..., provider=...)`, lazy `reveal_puzzle(..., provider=...)`, and single-call lazy takeaway caching + AtCoder topic backfill in `submit_attempt`.

### Task 4: Views, URLs, Templates & Frontend Cleanup
- **Files:** `trainer/urls.py`, `trainer/views.py`, `trainer/templates/trainer/play.html`, `trainer/templates/trainer/partials/puzzle_card.html`, `trainer/templates/trainer/partials/coaching_turn.html`, `trainer/static/trainer/js/app.js`, `trainer/static/trainer/sw.js`, `tests/test_views_and_flows.py`
- Delete `api_prefetch_puzzle` route/view and all client prefetch code in `play.html` / `app.js`; bump `sw.js` cache to `cp-trainer-shell-v2`.
- Remove AI throttling from `api_next_puzzle`, `api_pack_preview`, `api_pack_swap`; add cache-miss-only AI throttling and clean error handling to `api_get_hint` and `api_reveal_puzzle`.

### Task 5: Full Verification
- Run `.venv/bin/pip install -e ".[dev]"`, `manage.py check`, `manage.py makemigrations --check --dry-run`, `pytest -v`, and grep for any lingering Gemini or prefetch references.
