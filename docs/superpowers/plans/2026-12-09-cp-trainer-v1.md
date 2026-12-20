# CP Trainer v1 Implementation Plan

> **Historical note (2026-12-16):** This document captures the initial v1 build. For the current 0-AI-call lazy architecture and OpenAI (`gpt-5.6-terra`) provider, see [2026-12-16-lazy-openai-refactor.md](2026-12-16-lazy-openai-refactor.md) and the revised [2026-12-07-cp-trainer-design.md](../specs/2026-12-07-cp-trainer-design.md).

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Build CP Trainer, a mobile-first Django + HTMX PWA backed by Gemini (`google-genai`) that turns real Codeforces and AtCoder problems into 1–3 minute open-ended C++ snippet puzzles with Socratic coaching and passphrase-gated club mini-packs.

**Architecture:** Single Python/Django project (`cp_trainer`) with strict separation between data/selection (`models.py`, `problem_bank.py`, `ingestion.py`), LLM reliability (`trainer/ai/` behind `LLMProvider` with `google-genai` Interactions API + Pydantic), game rules (`services.py`), layered throttling (`throttling.py`), and thin HTMX views (`views.py`, `templates/`, `static/`). Local dev uses SQLite; production switches to Supabase Free Tier PostgreSQL via `DATABASE_URL` and serves static/PWA assets with WhiteNoise for $0/month hosting.

**Tech Stack:** Python 3.12+, Django 5.x, `google-genai >= 3.5.0`, Pydantic v2, `dj-database-url`, `psycopg[binary]`, WhiteNoise, Gunicorn, HTMX, Highlight.js (C++ only), `pytest` + `pytest-django`.

**Spec:** [2026-12-07-cp-trainer-design.md](../specs/2026-12-07-cp-trainer-design.md)

---

## Global Constraints

- **C++ only** for all puzzle code snippets; no Python/multi-language snippets or language toggle.
- Missing-step marker in partial snippets must be exact: `// TODO - CODE HERE`.
- Distilled problem brief must be 2–4 concise sentences preserving concrete problem context/premise plus key constraints (never hollow abstract formulas, never multi-paragraph lore).
- Open-ended plain English / pseudocode / math answers; up to **3 attempts** per puzzle (`Turn 1 of 3` .. `Turn 3 of 3`).
- `completed_cpp`, `takeaway`, and `rubric` must **never** appear in initial HTML/JSON or on partial/incorrect Turns 1–2; unlock only on `solved`, `revealed`, or Attempt 3 completion.
- **Memoized random selection:** pick one random unseen eligible `SourceProblem` matching filters first; return cached non-flagged `Puzzle` for `(source_problem, CURRENT_PROMPT_VERSION)` on hit, or generate + persist + backfill AtCoder topics on miss.
- Gemini models via `google-genai` Interactions API (`client.interactions.create(..., store=False, response_format=...)`, **no deprecated `temperature`/`top_p`/`top_k`**): primary `GEMINI_MODEL` = `gemini-3.8-flash`, 429 burst fallback `GEMINI_FALLBACK_MODEL` = `gemini-3.5-flash-lite`.
- Opening shared `/p/<id>`, `/pack/<code>`, tapping **Hint**, and tapping **Reveal** must consume **0 runtime AI calls**.
- Zero user accounts/logins for playing; `PACK_ADMIN_PASSPHRASE` gates `/packs/new` & pack preview/publish via constant-time `secrets.compare_digest` (open locally if env var unset).
- Layered throttling sized for ~40 concurrent club students behind one school Wi-Fi NAT IP, plus DB-backed `DailyAIUsage` global daily cap.
- **Lichess-style Rated vs. Practice mode:** **Rated mode** draws random-topic puzzles near `player_rating ± 150` (widening cleanly if exhausted) and updates local Elo (`K = 32`, starting at `800`); any manual difficulty band, custom min–max range, or specific topic runs in **Practice (Unrated)** mode with zero Elo change.
- Automated tests run 100% offline and deterministically using `FakeLLMProvider` (zero live Gemini or network calls).
- Git commits follow Conventional Commits on feature branch `feat/cp-trainer-v1`, staging exact file paths only (never commit directly to `main`).

## Review Focus

1. **School Wi-Fi NAT collision (40 students, 1 IP):** 40 distinct client tokens submitting attempts from the same IP within a minute must pass, while 1 client spamming rapid attempts gets HTTP 429 -> pinned in Task 5.
2. **Solution & rubric non-leakage:** Neither `GET /`, `GET /p/<id>`, `POST /api/puzzles/next`, nor Turns 1–2 (`partial`/`incorrect`) may leak `completed_cpp`, `takeaway`, or `rubric` anywhere in JSON or HTML -> pinned in Tasks 4 & 6.
3. **Malformed AI output / missing `// TODO - CODE HERE`:** Invalid JSON, missing marker, or wrong hint count triggers 1 automatic retry and then raises `AIGenerationError` cleanly; UI preserves the player's typed draft without corrupting streak -> pinned in Tasks 3 & 6.
4. **Empty filter pool (`AtCoder + Topic` or exhausted custom range):** Returns a structured `NoEligibleProblemError` and a clear user-facing message (never 500 `IndexError` or infinite loop) -> pinned in Tasks 1, 4, & 6.
5. **Blind mode spoiler isolation & `/p/<id>` returning-visitor restore:** Blind mode hides platform and rating everywhere in initial HTML until resolution; `GET /p/<id>` always renders clean Turn 1 from server while exposing safe client restore hook for the current device's `localStorage` history -> pinned in Task 6.

---

## File Map

- `pyproject.toml`, `.env.example`, `.gitignore`, `manage.py`, `Dockerfile`, `README.md` — project packaging, env config, deployment.
- `config/{__init__,settings,urls,wsgi}.py` — Django project config (SQLite default, `DATABASE_URL` Supabase Postgres support, WhiteNoise).
- `trainer/config.py` — single home for tuning constants (`CURRENT_PROMPT_VERSION`, `ALLOWED_TOPICS`, `DIFFICULTY_BANDS`, `MAX_ATTEMPTS`, Elo constants, AtCoder difficulty calibration, throttle defaults).
- `trainer/models.py` + `trainer/migrations/0001_initial.py` — `SourceProblem`, `Puzzle`, `Pack`, `PackPuzzle`, `PuzzleReport`, `DailyAIUsage`.
- `trainer/data/starter_problems.json` — 20 real, attributed Codeforces & AtCoder problems spanning all bands & topics for offline dev/testing.
- `trainer/problem_bank.py` — AtCoder difficulty normalization, eligibility filtering, uniform random `SourceProblem` selector, starter seeding, `import_topics_map`.
- `trainer/ingestion.py` + `trainer/management/commands/{seed_starter,ingest,import_tags}.py` — bulk ingestion parsers/importers for `open-r1/codeforces` and `deepmind/code_contests` + Kenkoooo.
- `trainer/ai/{schemas,prompts,provider,tasks}.py` — Pydantic contracts, grounded/Socratic prompts, `LLMProvider` protocol + `GeminiProvider` (queue, backoff, 429 failover, retry) + `FakeLLMProvider`, puzzle generation & coaching task wrappers.
- `trainer/services.py` — game rules & orchestration (memoized draw, attempt evaluation & solution gating, hints/reveal/report, pack preview/swap/publish).
- `trainer/throttling.py` — anonymous client token, per-client & NAT-tolerant per-IP limiters, DB-backed `DailyAIUsage` budget cap, constant-time passphrase verification.
- `trainer/views.py`, `trainer/urls.py` — thin HTTP/HTMX handlers and PWA routes.
- `trainer/templates/trainer/**`, `trainer/static/trainer/**` — mobile-first dark PWA UI, HTMX partials, `app.css`, `app.js` (`localStorage` rating/streak/history/pack progress, `/p/<id>` restore, post-engagement prefetch), `manifest.webmanifest`, `sw.js`.
- `tests/{conftest,test_models_and_problem_bank,test_ingestion,test_ai_engine,test_services,test_throttling,test_views_and_flows}.py`.

---

### Task 1: Project Scaffolding, Django Models & Problem Bank

**Files:**
- Create: `pyproject.toml`, `.env.example`, `manage.py`
- Modify: `.gitignore`
- Create: `config/__init__.py`, `config/settings.py`, `config/urls.py`, `config/wsgi.py`
- Create: `trainer/__init__.py`, `trainer/apps.py`, `trainer/config.py`, `trainer/models.py`, `trainer/migrations/0001_initial.py`, `trainer/problem_bank.py`, `trainer/data/starter_problems.json`
- Create: `trainer/management/__init__.py`, `trainer/management/commands/__init__.py`, `trainer/management/commands/seed_starter.py`, `trainer/management/commands/import_tags.py`
- Test: `tests/conftest.py`, `tests/test_models_and_problem_bank.py`

**Interfaces:**
- Consumes: none (foundation task).
- Produces:
  - Constants in `trainer/config.py`: `CURRENT_PROMPT_VERSION: str`, `ALLOWED_TOPICS: tuple[str, ...]`, `DIFFICULTY_BANDS: dict[str, tuple[int, int]]`, `MAX_ATTEMPTS: int = 3`, `ELO_K_FACTOR: int = 32`, `DEFAULT_RATING: int = 800`.
  - Django models in `trainer/models.py`: `SourceProblem`, `Puzzle`, `Pack`, `PackPuzzle`, `PuzzleReport`, `DailyAIUsage`.
  - Functions in `trainer/problem_bank.py`:
    - `normalize_atcoder_difficulty(raw_difficulty: int) -> int`
    - `is_text_only_problem(statement: str, tags: list[str] | None = None) -> bool`
    - `ProblemFilter` dataclass (`platform: Literal["both", "codeforces", "atcoder"]`, `band: Literal["rated", "all", "warmup", "club_core", "contest_solid", "hard", "custom"]`, `player_rating: int | None = None`, `min_rating: int | None = None`, `max_rating: int | None = None`, `topic: str | None = None`, `exclude_source_ids: set[int] = field(default_factory=set)`)
    - Note on `band="rated"`: ignores topic (always random topic), filters `normalized_difficulty` to `[player_rating - 150, player_rating + 150]`, and if that narrow window is empty/exhausted widens to `±300` then full eligible pool so a player is never dead-ended.
    - `NoEligibleProblemError(Exception)` (with `reason: Literal["empty_atcoder_topic", "exhausted", "no_match"]`)
    - `draw_random_source_problem(filters: ProblemFilter, *, prompt_version: str = CURRENT_PROMPT_VERSION, rng: random.Random | None = None) -> SourceProblem`
    - `seed_starter_problems() -> int`
    - `import_topics_map(mapping: dict[str, list[str]]) -> int`

- [ ] **Step 1: Scaffold Python/Django project & virtual environment**

Create `pyproject.toml` (dependencies: `django>=5.1,<6`, `google-genai>=3.5.0`, `pydantic>=2.9`, `dj-database-url>=2.3`, `psycopg[binary]>=3.2`, `whitenoise>=6.8`, `gunicorn>=23.0`; dev dependencies: `pytest>=8.3`, `pytest-django>=4.9`, `httpx>=0.27`), `.env.example`, updated `.gitignore`, `manage.py`, `config/` (`settings.py` using SQLite by default and `dj_database_url.config()` when `DATABASE_URL` is set, with `conn_max_age=600` and `ssl_require` support for Supabase), `trainer/apps.py`, and empty stubs for `trainer/config.py`, `trainer/models.py`, `trainer/problem_bank.py`.
Install with `uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"`.

- [ ] **Step 2: Write the failing tests in `tests/test_models_and_problem_bank.py`**

Include tests covering:
```python
def test_normalize_atcoder_difficulty_maps_beginner_abc_into_warmup():
    assert 800 <= normalize_atcoder_difficulty(200) <= 1100
    assert 1200 <= normalize_atcoder_difficulty(800) <= 1500
    assert normalize_atcoder_difficulty(1600) >= 1800

def test_is_text_only_problem_rejects_images_and_interactive():
    assert is_text_only_problem("There are N cakes on a table.", ["dp"]) is True
    assert is_text_only_problem("See figure <img src='a.png'>", ["dp"]) is False
    assert is_text_only_problem(r"Shown in \includegraphics{g.png}", []) is False
    assert is_text_only_problem("This is an interactive problem.", ["interactive"]) is False

def test_draw_random_source_problem_respects_all_bands_custom_atcoder_raw_and_exclusions(db):
    # Creates CF (raw=1400, norm=1400, topics=["dp"]), AtCoder (raw=600, norm=1200, topics=[]),
    # and a flagged-only source problem.
    # Verifies:
    # - band="all" can draw both CF and AtCoder
    # - platform="atcoder" + band="custom" (min=500, max=700) filters on raw_difficulty=600
    # - exclude_source_ids excludes already-seen problems
    # - source problem whose current-version puzzle is flagged is skipped
    # - platform="atcoder" + topic="dp" with no tagged AtCoder problems raises NoEligibleProblemError(reason="empty_atcoder_topic")

def test_seed_starter_problems_is_idempotent_and_covers_both_platforms_and_bands(db):
    created = seed_starter_problems()
    assert created >= 16
    assert seed_starter_problems() == 0
    assert SourceProblem.objects.filter(platform="codeforces").exists()
    assert SourceProblem.objects.filter(platform="atcoder").exists()

def test_import_topics_map_merges_valid_topics_only(db):
    # Verifies unknown tags are ignored, valid ALLOWED_TOPICS are deduplicated and saved on matching external_id.
```

- [ ] **Step 3: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_models_and_problem_bank.py -v`
Expected: FAIL (`ImportError` / missing models & functions).

- [ ] **Step 4: Implement `trainer/config.py`, `trainer/models.py`, migration, `trainer/data/starter_problems.json`, `trainer/problem_bank.py`, and management commands**

Key details to pin:
- `ALLOWED_TOPICS` = all 36 official non-interactive Codeforces tags (exact lowercase strings): `("2-sat", "binary search", "bitmasks", "brute force", "chinese remainder theorem", "combinatorics", "communication", "constructive algorithms", "data structures", "dfs and similar", "divide and conquer", "dp", "dsu", "expression parsing", "fft", "flows", "games", "geometry", "graph matchings", "graphs", "greedy", "hashing", "implementation", "math", "matrices", "meet-in-the-middle", "number theory", "probabilities", "schedules", "shortest paths", "sortings", "string suffix structures", "strings", "ternary search", "trees", "two pointers")`. (`interactive` is excluded by Section 3's text-only eligibility rule.)
- `DIFFICULTY_BANDS = {"warmup": (800, 1100), "club_core": (1100, 1500), "contest_solid": (1500, 1900), "hard": (1900, 2300)}`.
- `normalize_atcoder_difficulty(raw_difficulty)`: piecewise/linear calibration mapping negative/0..400 → ~800..1050, 400..1600 → ~1050..1900, >1600 → `round(raw_difficulty + 300)` (clamped ≥ 800).
- `Puzzle.id` and `Pack.code`: 8-char URL-safe random IDs (`secrets.token_urlsafe(6)[:8]` or Crockford/alphanumeric alphabet via `secrets.choice`). `Puzzle` has `UniqueConstraint` or index on `(source_problem, prompt_version)` while allowing multiple versions `1:N`.
- `starter_problems.json`: 20 real, well-known public Codeforces & AtCoder problems (CC-BY-4.0 attributed with real official URLs, grounded statements, constraints, CF editorials / AtCoder accepted C++ code, authentic ratings, and normalized topics across all 4 preset bands and both platforms).
- `draw_random_source_problem(...)`: queries `SourceProblem.objects.filter(is_eligible=True)`, applies platform/difficulty/topic filters (using `raw_difficulty` when `platform == "atcoder"` and `band == "custom"`, else `normalized_difficulty`; topic matching compatible with both SQLite and PostgreSQL—e.g. filtering normalized tags reliably across backends without Postgres-only JSON operators), excludes `exclude_source_ids` and any `SourceProblem` whose `Puzzle(prompt_version=prompt_version, is_flagged=True)` exists (unless a non-flagged one exists), raises `NoEligibleProblemError` with exact `reason` when empty, else picks uniformly via `rng.choice(candidate_ids)`.
- Run `.venv/bin/python manage.py makemigrations trainer` to create `trainer/migrations/0001_initial.py`.

- [ ] **Step 5: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_models_and_problem_bank.py -v`
Expected: PASS (all tests green).

- [ ] **Step 6: Commit**

```bash
git add pyproject.toml .env.example .gitignore manage.py config/ trainer/ tests/conftest.py tests/test_models_and_problem_bank.py
git commit -m "feat: scaffold Django project, models, starter seed, and problem bank"
```

---

### Task 2: Bulk Dataset Ingestion Pipeline (`manage.py ingest`)

**Files:**
- Create: `trainer/ingestion.py`
- Create: `trainer/management/commands/ingest.py`
- Test: `tests/test_ingestion.py`

**Interfaces:**
- Consumes: `SourceProblem`, `normalize_atcoder_difficulty`, `is_text_only_problem`, `ALLOWED_TOPICS` from Task 1.
- Produces:
  - `map_cf_tags(raw_tags: list[str]) -> list[str]` (normalizes lowercase/whitespace and preserves every Codeforces tag in the 36-tag `ALLOWED_TOPICS` 1:1, dropping unknown tags or `interactive`).
  - `parse_open_r1_cf_row(row: dict) -> dict | None` (returns normalized `SourceProblem` field dict or `None` if missing `editorial`/`rating`, image-dependent, or interactive).
  - `parse_atcoder_code_contests_row(row: dict, kenkoooo_models: dict[str, dict], kenkoooo_problems: dict[str, dict]) -> dict | None` (matches AtCoder English statement + verified accepted C++ solution + Kenkoooo difficulty; returns normalized dict or `None` if missing English text, C++ solution, or difficulty, or image/interactive).
  - `upsert_source_problems(records: Iterable[dict]) -> tuple[int, int]` (returns `(created_count, updated_count)`).
  - `python manage.py ingest --source {codeforces,atcoder,all} [--limit N] [--cf-file PATH] [--atcoder-file PATH]`.

- [ ] **Step 1: Write the failing tests in `tests/test_ingestion.py`**

```python
def test_parse_open_r1_cf_row_accepts_editorial_problem_and_maps_tags():
    # Valid row with rating="1500", editorial present, tags=["dp", "binary search", "implementation", "two pointers"]
    # -> returns dict with external_id="cf:1800E", raw_difficulty=1500, normalized_difficulty=1500, topics=["dp", "binary search", "implementation", "two pointers"]

def test_parse_open_r1_cf_row_rejects_missing_editorial_or_image_statement():
    # Empty editorial -> None; <img> in description -> None; non-numeric/missing rating -> None

def test_parse_atcoder_code_contests_row_joins_kenkoooo_and_extracts_cpp_solution():
    # Row with source=AtCoder, English statement, accepted C++ solution (language=CPP), matching Kenkoooo model difficulty=650
    # -> returns dict with platform="atcoder", raw_difficulty=650, normalized_difficulty=normalize_atcoder_difficulty(650),
    #    reference_solution containing the C++ code, topics=[]

def test_parse_atcoder_row_rejects_japanese_only_or_missing_cpp_or_missing_difficulty():
    # Japanese-only description -> None; Python-only solution -> None; missing Kenkoooo difficulty -> None

def test_upsert_source_problems_is_idempotent_and_preserves_existing_atcoder_topics(db):
    # Re-ingesting an AtCoder problem that already had topics=["dp"] backfilled preserves those topics instead of wiping them to [].
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_ingestion.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'trainer.ingestion'`).

- [ ] **Step 3: Implement `trainer/ingestion.py` and `trainer/management/commands/ingest.py`**

- Support reading from HuggingFace Datasets Server paginated JSON (`https://datasets-server.huggingface.co/rows`) and Kenkoooo JSON (`https://kenkoooo.com/atcoder/resources/problems.json` & `problem-models.json`) via `httpx`, PLUS optional local `--cf-file` / `--atcoder-file` JSONL paths for offline/bulk runs.
- In `upsert_source_problems`, preserve existing non-empty `topics` on AtCoder rows when incoming `topics` is empty so re-ingesting never wipes lazy/imported tags.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_ingestion.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add trainer/ingestion.py trainer/management/commands/ingest.py tests/test_ingestion.py
git commit -m "feat: add Codeforces and AtCoder dataset ingestion pipeline"
```

---

### Task 3: AI Engine (`trainer/ai/` — Schemas, Prompts, Gemini Provider & Tasks)

**Files:**
- Create: `trainer/ai/__init__.py`, `trainer/ai/schemas.py`, `trainer/ai/prompts.py`, `trainer/ai/provider.py`, `trainer/ai/tasks.py`
- Test: `tests/test_ai_engine.py`

**Interfaces:**
- Consumes: `ALLOWED_TOPICS` from `trainer/config.py`, `SourceProblem` & `Puzzle` models from Task 1.
- Produces:
  - `trainer/ai/schemas.py`:
    - `PuzzleRubricSchema(BaseModel)` (`core_insight: str`, `required_complexity: str`, `common_mistakes: list[str]`, `valid_alternatives: list[str]`)
    - `GeneratedPuzzleSchema(BaseModel)` (`brief: str`, `focus_prompt: str`, `topics: list[str]`, `cpp_snippet: str`, `completed_cpp: str`, `hints: list[str]`, `takeaway: str`, `rubric: PuzzleRubricSchema`)
    - `CoachReplySchema(BaseModel)` (`status: Literal["solved", "partial", "incorrect"]`, `feedback: str`, `missed_aspect: Literal["none", "complexity", "edge_case", "logic", "incomplete"]`)
  - `trainer/ai/provider.py`:
    - `AIGenerationError(Exception)`, `AIRateLimitError(AIGenerationError)`
    - `LLMProvider(Protocol)` with `generate_structured(prompt: str, system_instruction: str, response_model: type[T]) -> T`
    - `GeminiProvider` (uses `google.genai.Client`, `client.interactions.create(..., store=False, response_format={"type": "text", "mime_type": "application/json", "schema": response_model.model_json_schema()})`, `threading.Semaphore`, jittered backoff, primary `gemini-3.8-flash` → fallback `gemini-3.5-flash-lite` on 429, 1 retry on malformed/invalid schema output)
    - `FakeLLMProvider` (scriptable deterministic responses for tests)
    - `get_default_provider() -> LLMProvider`
  - `trainer/ai/tasks.py`:
    - `generate_puzzle_from_source(source: SourceProblem, provider: LLMProvider) -> GeneratedPuzzleSchema`
    - `evaluate_coaching_turn(puzzle: Puzzle, history: list[dict[str, str]], user_answer: str, attempt_number: int, provider: LLMProvider) -> CoachReplySchema`

- [ ] **Step 1: Write the failing tests in `tests/test_ai_engine.py`**

```python
def test_generated_puzzle_schema_enforces_todo_marker_two_hints_and_allowed_topics():
    # Valid payload with "// TODO - CODE HERE" in cpp_snippet, 2 hints, topics=["dp", "unknown"] -> normalizes/rejects invalid topics & passes valid
    # Missing "// TODO - CODE HERE" -> ValidationError
    # Only 1 hint or 3 hints -> ValidationError
    # Empty brief or completed_cpp still containing "// TODO - CODE HERE" -> ValidationError

def test_gemini_provider_retries_once_on_malformed_json_then_succeeds():
    # Fake underlying interactions client returns invalid JSON once, then valid CoachReplySchema JSON -> succeeds on attempt 2.

def test_malformed_or_missing_todo_marker_retries_once_then_raises():
    # Returns cpp_snippet missing "// TODO - CODE HERE" twice -> raises AIGenerationError.

def test_gemini_provider_fails_over_from_38_flash_to_35_flash_lite_on_429():
    # Mock interactions.create raises 429 error on model="gemini-3.8-flash", succeeds on model="gemini-3.5-flash-lite".
    # Asserts called models == ["gemini-3.8-flash", "gemini-3.5-flash-lite"], store=False, and no deprecated temperature/top_p/top_k kwargs passed.

def test_prompts_require_grounded_brief_cpp_only_and_accept_valid_alternatives(sample_source):
    # Checks puzzle generator system/user prompt mentions "// TODO - CODE HERE", C++ only, concrete premise (not hollow formulas), and includes source editorial/solution.
    # Checks coach prompt includes rubric, forbids spoiling on turns 1-2, and explicitly accepts valid alternative approaches.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_ai_engine.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'trainer.ai'`).

- [ ] **Step 3: Implement `trainer/ai/{schemas,prompts,provider,tasks}.py`**

- In `GeneratedPuzzleSchema`:
  - Validator checks `"// TODO - CODE HERE" in cpp_snippet` and `"// TODO - CODE HERE" not in completed_cpp`.
  - Validator checks `len(hints) == 2` and non-empty strings.
  - Validator filters/validates `topics` against `ALLOWED_TOPICS` (requires 1..3 valid tags).
- In `GeminiProvider`:
  - Uses `client.interactions.create(model=model, system_instruction=system_instruction, input=prompt, store=False, response_format={"type": "text", "mime_type": "application/json", "schema": response_model.model_json_schema()})` with **no** deprecated sampling params.
  - Injects an optional `client` and `sleep_fn` in `__init__` so unit tests exercise retry, semaphore, and 429 failover deterministically in 0ms!

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_ai_engine.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add trainer/ai/ tests/test_ai_engine.py
git commit -m "feat: add AI engine with Pydantic schemas, prompts, and Gemini failover"
```

---

### Task 4: Game Service Layer (`trainer/services.py`)

**Files:**
- Create: `trainer/services.py`
- Test: `tests/test_services.py`

**Interfaces:**
- Consumes: `SourceProblem`, `Puzzle`, `Pack`, `PackPuzzle`, `PuzzleReport`, `DailyAIUsage` (Task 1); `ProblemFilter`, `NoEligibleProblemError`, `draw_random_source_problem` (Task 1); `LLMProvider`, `generate_puzzle_from_source`, `evaluate_coaching_turn` (Task 3).
- Produces (dataclasses & functions in `trainer/services.py`):
  - `PublicPuzzleDTO` (id, source_problem_id, platform, platform_label, raw_difficulty, normalized_difficulty, brief, focus_prompt, cpp_snippet, blind_mode, is_rated, hint_count=2, max_attempts=3 — **never contains `completed_cpp`, `takeaway`, or `rubric`**)
  - `ResolutionDTO` (completed_cpp, takeaway, original_url, platform, platform_label, raw_difficulty, normalized_difficulty, topics)
  - `AttemptResultDTO` (attempt_number, status, feedback, missed_aspect, is_finished, resolution: `ResolutionDTO | None`)
  - `draw_puzzle(filters: ProblemFilter, *, blind_mode: bool = False, provider: LLMProvider, rng: random.Random | None = None) -> tuple[PublicPuzzleDTO, bool]` (second bool is `cache_hit`)
  - `get_public_puzzle(puzzle_id: str, *, blind_mode: bool = False) -> PublicPuzzleDTO`
  - `submit_attempt(puzzle_id: str, *, history: list[dict[str, str]], user_answer: str, attempt_number: int, provider: LLMProvider) -> AttemptResultDTO`
  - `get_hint(puzzle_id: str, hint_index: int) -> str` (0 AI calls; `hint_index` in `{1, 2}`)
  - `reveal_puzzle(puzzle_id: str) -> ResolutionDTO` (0 AI calls)
  - `report_puzzle(puzzle_id: str, reason: str) -> None` (creates `PuzzleReport`, sets `puzzle.is_flagged = True`)
  - `preview_pack(filters: ProblemFilter, *, count: int, blind_mode: bool, provider: LLMProvider) -> list[PublicPuzzleDTO]`
  - `swap_pack_slot(filters: ProblemFilter, *, exclude_puzzle_ids: list[str], blind_mode: bool, provider: LLMProvider) -> PublicPuzzleDTO`
  - `publish_pack(title: str, puzzle_ids: list[str], *, blind_mode: bool = False) -> Pack`
  - `get_pack_view(pack_code: str) -> dict` (code, title, blind_mode, puzzles: `list[PublicPuzzleDTO]`)

- [ ] **Step 1: Write the failing tests in `tests/test_services.py`**

```python
def test_draw_puzzle_memoizes_by_source_problem_and_prompt_version(db, fake_provider):
    # First draw on a single eligible SourceProblem -> cache_hit=False, calls provider once, persists Puzzle, increments DailyAIUsage.generation_calls.
    # Second draw on same SourceProblem (without excluding it) -> cache_hit=True, provider call count unchanged!
    # Also verifies AtCoder SourceProblem with topics=[] gets backfilled from generated puzzle topics.

def test_no_solution_or_rubric_leaked_in_public_or_partial_attempt_dtos(db, fake_provider):
    # draw_puzzle & get_public_puzzle DTOs contain no completed_cpp, takeaway, or rubric fields.
    # submit_attempt with attempt_number=1 and status="partial" -> is_finished=False, resolution=None.
    # submit_attempt with attempt_number=2 and status="incorrect" -> is_finished=False, resolution=None.

def test_submit_attempt_unlocks_resolution_on_solved_or_attempt_3(db, fake_provider):
    # status="solved" on attempt 1 -> is_finished=True, resolution populated with completed_cpp, takeaway, original_url.
    # status="incorrect" on attempt 3 -> is_finished=True, resolution populated.
    # attempt_number=4 raises ValueError.

def test_hint_and_reveal_make_zero_ai_calls(db, fake_provider):
    # get_hint(id, 1), get_hint(id, 2), reveal_puzzle(id) -> zero provider invocations, zero DailyAIUsage increments.

def test_report_puzzle_flags_puzzle_and_excludes_it_from_future_draws(db, fake_provider):
    # report_puzzle(id, "wrong_solution") creates PuzzleReport and sets is_flagged=True.

def test_publish_pack_is_immutable_and_validates_count_2_to_8(db, fake_provider):
    # preview_pack(count=3) -> 3 distinct puzzles; publish_pack("Tuesday DP", ids, blind_mode=True) -> get_pack_view returns ordered 3 puzzles with blind_mode=True and zero AI calls.
    # count < 2 or > 8 raises ValueError.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_services.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'trainer.services'`).

- [ ] **Step 3: Implement `trainer/services.py`**

- Use `DailyAIUsage.objects.get_or_create(date=timezone.localdate())` with atomic `F()` expression updates (`generation_calls=F("generation_calls") + 1` / `coaching_calls=F("coaching_calls") + 1`) **only** when an actual AI call runs (cache misses in `draw_puzzle` and turns in `submit_attempt`—never on cache hits, hints, reveals, or shared pack loads).
- Keep `PublicPuzzleDTO` strictly typed as a dataclass without private fields so views/templates literally cannot access `completed_cpp`, `takeaway`, or `rubric` before resolution.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_services.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add trainer/services.py tests/test_services.py
git commit -m "feat: implement memoized game service, coaching rules, and club packs"
```

---

### Task 5: Layered Throttling, Daily Budget Cap & Officer Passphrase Gate

**Files:**
- Create: `trainer/throttling.py`
- Test: `tests/test_throttling.py`

**Interfaces:**
- Consumes: `DailyAIUsage` (Task 1), throttle settings in `trainer/config.py` / `config/settings.py`.
- Produces:
  - `ThrottleDecision` dataclass (`allowed: bool`, `retry_after_seconds: int`, `reason: Literal["ok", "client_rate_limit", "ip_rate_limit", "daily_budget_exceeded"]`)
  - `SlidingWindowLimiter` (thread-safe in-memory sliding window counter with injectable `clock` for deterministic tests)
  - `check_ai_request_allowed(client_token: str, ip_address: str, *, limiter: SlidingWindowLimiter | None = None) -> ThrottleDecision`
  - `get_or_create_client_token(request) -> tuple[str, bool]` (reads anonymous cookie `cp_client_id`, generates random token if missing)
  - `verify_pack_passphrase(provided: str | None) -> bool` (constant-time `secrets.compare_digest` against `settings.PACK_ADMIN_PASSPHRASE`; returns `True` when `PACK_ADMIN_PASSPHRASE` is unset/empty in local dev)

- [ ] **Step 1: Write the failing tests in `tests/test_throttling.py`**

```python
def test_forty_school_wifi_students_same_ip_not_blocked_while_single_client_throttled(db):
    # Simulates 40 distinct client_tokens from ip="203.0.113.10" each making 3 AI calls within 60s -> all 120 allowed!
    # One single client_token making burst beyond per-client cap (e.g. > 12/min) -> blocked with reason="client_rate_limit" and retry_after_seconds > 0.

def test_nat_ip_ceiling_blocks_extreme_flood(db):
    # Excessive requests exceeding NAT IP ceiling (e.g. > 240/min from one IP) -> blocked with reason="ip_rate_limit".

def test_daily_ai_budget_circuit_breaker_uses_persisted_db_usage(db):
    # Sets DailyAIUsage(today, generation_calls=..., coaching_calls=...) == settings.DAILY_AI_BUDGET
    # -> blocked with reason="daily_budget_exceeded" even on a fresh limiter instance (simulating server restart).

def test_verify_pack_passphrase_constant_time_and_open_when_unset(settings):
    # PACK_ADMIN_PASSPHRASE="" -> True; PACK_ADMIN_PASSPHRASE="club-secret" -> True only for exact match, False for None/wrong.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_throttling.py -v`
Expected: FAIL (`ModuleNotFoundError: No module named 'trainer.throttling'`).

- [ ] **Step 3: Implement `trainer/throttling.py`**

- Defaults in `trainer/config.py` (overridable via Django settings/env):
  - `CLIENT_AI_LIMIT_PER_MIN = 12`
  - `IP_AI_LIMIT_PER_MIN = 240` (comfortably accommodates ~40 concurrent club students at ~6 AI turns/min max burst behind 1 school Wi-Fi IP)
  - `DAILY_AI_BUDGET = 900` (configurable via `DAILY_AI_BUDGET` env var)
- Read client IP cleanly from `X-Forwarded-For` (first hop behind reverse proxy like Render) falling back to `REMOTE_ADDR`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_throttling.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add trainer/throttling.py tests/test_throttling.py
git commit -m "feat: add NAT-safe layered throttling, daily budget cap, and passphrase gate"
```

---

### Task 6: Django Views, HTMX Endpoints & Mobile-First Dark PWA UI

**Files:**
- Modify: `config/urls.py`
- Create: `trainer/urls.py`, `trainer/views.py`
- Create: `trainer/templates/trainer/base.html`, `play.html`, `shared_puzzle.html`, `pack_builder.html`, `pack_runner.html`
- Create: `trainer/templates/trainer/partials/{puzzle_card,coaching_turn,hint_box,resolution_card,pack_preview,error_banner}.html`
- Create: `trainer/static/trainer/css/app.css`, `trainer/static/trainer/js/app.js`, `trainer/static/trainer/manifest.webmanifest`, `trainer/static/trainer/sw.js`
- Test: `tests/test_views_and_flows.py`

**Interfaces:**
- Consumes: All functions & DTOs from `trainer/services.py` (Task 4), throttling & passphrase helpers from `trainer/throttling.py` (Task 5), `get_default_provider` from `trainer/ai/provider.py` (Task 3).
- Produces (URL endpoints):
  - Pages: `GET /`, `GET /p/<str:puzzle_id>`, `GET /packs/new`, `GET /pack/<str:pack_code>`, `GET /manifest.webmanifest`, `GET /sw.js`
  - HTMX / JSON API:
    - `POST /api/puzzles/next`
    - `POST /api/puzzles/prefetch`
    - `POST /api/puzzles/<str:puzzle_id>/attempt`
    - `POST /api/puzzles/<str:puzzle_id>/hint`
    - `POST /api/puzzles/<str:puzzle_id>/reveal`
    - `POST /api/puzzles/<str:puzzle_id>/report`
    - `POST /api/packs/preview`
    - `POST /api/packs/swap`
    - `POST /api/packs`

- [ ] **Step 1: Write the failing tests in `tests/test_views_and_flows.py`**

```python
def test_home_page_renders_filters_blind_toggle_and_no_python_snippet_toggle(client, db):
    # GET / returns 200; contains "All ratings", "Blind", "Codeforces", "AtCoder"; does NOT contain a Python snippet toggle.

def test_no_solution_or_rubric_leaked_in_initial_or_partial_responses(client, db, override_fake_provider):
    # POST /api/puzzles/next returns 200 HTML with "// TODO - CODE HERE" and NO completed_cpp, takeaway, or rubric text.
    # POST /api/puzzles/<id>/attempt (turn 1 partial) returns coach nudge and still NO completed_cpp/takeaway/rubric.
    # POST /api/puzzles/<id>/attempt (solved) or /reveal returns completed_cpp, takeaway, and original_url.

def test_blind_mode_hides_platform_and_rating_until_resolution(client, db, override_fake_provider):
    # POST /api/puzzles/next with blind_mode=1 -> HTML contains "Blind Mode" and does NOT contain raw rating or platform badge.
    # POST /api/puzzles/<id>/reveal -> HTML reveals authentic platform badge and rating.

def test_shared_puzzle_renders_clean_turn_1_with_client_restore_hook(client, db, override_fake_provider):
    # GET /p/<id> returns 200 with Turn 1 of 3, data-puzzle-id="<id>", and NO solution/takeaway in server HTML.

def test_empty_pool_and_atcoder_topic_return_clear_empty_state(client, db, override_fake_provider):
    # POST /api/puzzles/next with platform="atcoder", topic="dp" when no tagged AtCoder problems exist -> returns 200 friendly empty-state notice explaining AtCoder topics populate as puzzles are generated or imported (not 500).

def test_attempt_ai_error_preserves_user_draft_in_response(client, db, override_failing_provider):
    # Simulated AIGenerationError during /attempt -> returns friendly retry banner and echoes the user's submitted draft text back in the textarea.

def test_pack_builder_requires_passphrase_and_published_pack_is_public(client, db, settings, override_fake_provider):
    # With PACK_ADMIN_PASSPHRASE="secret": POST /api/packs/preview without header -> 403; with header -> 200 preview with Swap buttons;
    # POST /api/packs with header -> 200 with /pack/<code> link; GET /pack/<code> without passphrase -> 200 public Pack Runner!

def test_pwa_manifest_and_service_worker_served_with_correct_content_types(client):
    # GET /manifest.webmanifest -> 200 application/manifest+json; GET /sw.js -> 200 application/javascript.
```

- [ ] **Step 2: Run test to verify it fails**

Run: `.venv/bin/pytest tests/test_views_and_flows.py -v`
Expected: FAIL (`404` / missing `trainer.urls` & `trainer.views`).

- [ ] **Step 3: Implement `trainer/views.py`, `trainer/urls.py`, `config/urls.py`, templates, CSS, JS, and PWA files**

Important UX & security details to pin:
- **Mobile-first dark UI (`app.css`):** `max-width: 640px` centered column, full-bleed on phones (375–430px), zero horizontal page overflow, horizontal scroll contained inside `<pre><code>` C++ block, ≥44px touch targets, clear visual highlight on `// TODO - CODE HERE`, high contrast for evening couch play.
- **No Python snippet toggle anywhere** — C++ only.
- **Filter controls on `/`:** Mode switch (**Rated** = auto-matched `your_rating ± 150`, random topic, updates local Elo; **Practice (Unrated)** = unlocks Difficulty selector [`All ratings`, `Warm-up 800–1100`, `Club Core 1100–1500`, `Contest Solid 1500–1900`, `Hard 1900–2300`, `Custom min–max` dynamically labeling native AtCoder scale when `Platform = AtCoder`] and compact Topic `<select>` dropdown with `Random` + all 36 `ALLOWED_TOPICS`), plus Platform (`Both`, `Codeforces`, `AtCoder`) and **Blind mode ("Hide rating & platform")** checkbox available in both modes.
- **`app.js` local state (`localStorage`):**
  - Solo rating (Elo `K=32`, starts `800`, updated **only** when `is_rated === true`, resettable; skips Elo penalty if puzzle was reported), daily streak, total solved, seen `source_problem_id`s (sent with `/api/puzzles/next` & `/api/puzzles/prefetch`), and per-puzzle local history map (`cp_puzzle_history[puzzleId] = { turns, hintsUsed, outcome, resolution }`).
  - On `/p/<puzzle_id>` load: checks `cp_puzzle_history[puzzleId]`; if present, restores the visitor's own saved attempts/resolution view with a **"Replay fresh"** button that clears only that puzzle's local entry and returns to Turn 1.
  - **Smart Prefetch:** fires `POST /api/puzzles/prefetch` *once* only after the player engages with the current puzzle (first Submit, Hint, or Reveal)—never on initial page load.
  - **Club Pack Runner (`/pack/<code>`):** tracks per-pack progress in `localStorage[packCode]`, resumes cleanly on refresh, and builds a Wordle-style copyable summary card (`Tuesday DP Warm-up — 3/4 Solved • 1.7 avg attempts`) with Web Share / clipboard copy.
  - Auto-triggers Highlight.js (`hljs.highlightElement`) after every HTMX `htmx:afterSwap` event so newly loaded C++ snippets are syntax-highlighted cleanly.
- **Coaching turn state:** Client sends `attempt_number` (validated `1..3`), `answer` (trimmed, length-capped to 2,000 chars), and prior `history` JSON list (capped to 2 prior turns) with `POST /api/puzzles/<id>/attempt` so multi-tab play works cleanly with zero server-side user accounts; server still strictly gates `completed_cpp`/`takeaway` until `solved` or `attempt_number == 3`.
- **Starter seed ergonomics:** Run `python manage.py seed_starter` on local setup and Render startup (not implicitly inside `draw_random_source_problem`, so empty-DB tests stay deterministic).

- [ ] **Step 4: Run tests to verify they pass**

Run: `.venv/bin/pytest tests/test_views_and_flows.py -v`
Expected: PASS.

- [ ] **Step 5: Commit**

```bash
git add config/urls.py trainer/urls.py trainer/views.py trainer/templates/ trainer/static/ tests/test_views_and_flows.py
git commit -m "feat: add Django views, HTMX endpoints, and mobile-first PWA UI"
```

---

### Task 7: Production Packaging, Supabase & $0/Month Deploy Guide, and Full Verification

**Files:**
- Create: `Dockerfile`, `render.yaml`, `README.md`

**Interfaces:**
- Consumes: Complete Django app from Tasks 1–6.
- Produces: Reproducible production container (`gunicorn` + `WhiteNoise` + `collectstatic`), Render blueprint, and step-by-step local + Supabase Free Tier + Render $0/month setup guide.

- [ ] **Step 1: Create `Dockerfile`, `render.yaml`, and `README.md`**

- `Dockerfile`: `python:3.12-slim`, installs project dependencies, runs `python manage.py collectstatic --noinput`, starts `gunicorn config.wsgi:application --bind 0.0.0.0:${PORT:-8000} --workers 1 --threads 8 --timeout 60` (single worker with threads keeps the in-process AI semaphore/limiter coherent on a free-tier 512MB container!).
- `render.yaml`: documents build (`pip install . && python manage.py collectstatic --noinput`), pre-deploy/start (`python manage.py migrate && python manage.py seed_starter && gunicorn ...`), and required env vars (`DATABASE_URL`, `GEMINI_API_KEY`, `SECRET_KEY`, `PACK_ADMIN_PASSPHRASE`, `ALLOWED_HOSTS`).
- `README.md`: plain-English walkthrough covering:
  1. Running locally in 3 commands (SQLite + starter seed + `GEMINI_API_KEY`).
  2. Ingesting thousands of CF + AtCoder problems (`python manage.py ingest`) and optional `import_tags`.
  3. Connecting **Supabase Free Tier PostgreSQL** (where to copy the **IPv4 Transaction/Session Pooler** `DATABASE_URL` in Supabase Dashboard) and deploying free on **Render** ($0/month, noting free-tier 15-min idle sleep).

- [ ] **Step 2: Run full deterministic verification suite**

Run:
1. `.venv/bin/pytest -v` (all tests across all 6 test files — expected: 100% PASS)
2. `.venv/bin/python manage.py check` (expected: `System check identified no issues (0 silenced).`)
3. `.venv/bin/python manage.py collectstatic --noinput` (expected: succeeds cleanly with WhiteNoise storage)
4. `.venv/bin/python manage.py migrate --noinput && .venv/bin/python manage.py seed_starter` (expected: clean migration + seeded starter problems)

- [ ] **Step 3: Commit**

```bash
git add Dockerfile render.yaml README.md
git commit -m "chore: add Dockerfile, Render blueprint, and Supabase deploy README"
```

---

## Self-Review Checklist (Completed)

- **Spec coverage:** Every requirement from Sections 1–7 is covered: C++-only snippets (T1, T3, T6), `// TODO - CODE HERE` (T3, T6), grounded 2–4 sentence briefs (T3), Blind mode + All ratings + Custom native AtCoder range (T1, T6), Option A AtCoder topic auto-tagging + `import_tags` CLI + empty notice (T1, T4, T6), memoized random draw (T1, T4), `gemini-3.8-flash` → `gemini-3.5-flash-lite` 429 failover with `google-genai` Interactions API (T3), 0-AI-call Hints/Reveal/shared links (T4, T6), `/p/<id>` clean server Turn 1 + `localStorage` returning-visitor restore (T6), passphrase-gated Pack Builder + immutable `/pack/<code>` Runner + Wordle summary (T4, T5, T6), NAT-safe ~40-student throttling + DB `DailyAIUsage` cap (T5), Django + HTMX + Supabase $0/month setup (T1, T6, T7).
- **Type & interface consistency:** Checked `ProblemFilter`, `NoEligibleProblemError`, `PublicPuzzleDTO`, `ResolutionDTO`, `AttemptResultDTO`, `GeneratedPuzzleSchema`, `CoachReplySchema`, `LLMProvider`, `ThrottleDecision`, and `verify_pack_passphrase` across all 7 tasks.
- **Review Focus:** All 5 high-risk failure modes are pinned to concrete unit/integration tests in Tasks 1, 3, 4, 5, and 6.
- **Proportion:** Concise, unambiguous signatures + assertions without writing out full code transcripts.
