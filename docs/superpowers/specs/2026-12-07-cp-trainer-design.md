# CP Trainer — Design Specification

**Date:** 2026-12-07 (Revised 2026-12-09)  
**Status:** Approved

---

## 1. Intent & Why

Competitive programming practice usually demands a 15–60 minute unbroken block: reading a long, story-heavy contest statement, setting up I/O boilerplate, wrestling with implementation details, and debugging edge cases. When you're sitting on the couch with your phone for 5–15 minutes, that friction stops you from practicing at all.

**CP Trainer** is a phone-first, AI-backed competitive programming puzzle game that compresses real Codeforces and AtCoder problems into focused **1–3 minute** problem-solving exercises. Instead of testing trivia or syntax recognition, it distills a real problem into a short, grounded scenario (keeping enough context so it feels like real problem solving), shows a partial **C++** code skeleton with **one pivotal step missing** (such as a DP state/transition, greedy invariant, graph modeling choice, or complexity optimization), and asks you to explain *what* needs to happen next in your own words.

**Primary audiences [User-decided]:**
1. **Personal solo practice (primary):** Casual, high-signal brain workouts on a phone (couch-friendly, zero ceremony).
2. **School competitive programming club (secondary, kept lean):** A low-friction tool students (~40 concurrent at meetings) can open on their phones, plus a lightweight passphrase-gated Pack Builder for the ~5 club leads to share themed puzzle sets in club chat.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- **Genuine algorithmic thinking in 1–3 minutes:** Fast enough for a couch break, substantive enough that you actually exercise and improve CP intuition.
- **Short but grounded problem context:** Distill Codeforces/AtCoder lore down to 2–4 crisp sentences that keep the real-world premise (e.g., *"N cakes, party starts at X, Y people need to Z"*) plus key constraints—never bloated, never a hollow abstract formula.
- **Open-ended reasoning, not guessing by elimination:** Players articulate *what* needs to be done in plain English, rough pseudocode, or math shorthand.
- **Short Socratic coaching (up to 2–3 nudges):** When an answer is partially right or misses a constraint/edge case, the AI challenges that exact flaw rather than marking it bluntly wrong or dumping the answer.
- **Zero-login playing & sharing:** Anyone can play solo or open a shared `/p/:id` or `/pack/:code` link immediately with zero accounts; only creating club packs is gated by a shared officer passphrase.
- **High algorithmic accuracy:** Ground AI generation and coaching in real Codeforces editorials or verified accepted AtCoder C++ solutions so the app doesn't hallucinate broken transitions on harder (1600+) problems.
- **Owner-maintainable Python stack & $0/month cloud hosting [User-decided]:** Built in **Django + HTMX** (the stack the owner knows best), using SQLite locally and **Google Cloud Run + Supabase Free Tier PostgreSQL** in production.

### Non-Goals (v1)
- No Python/Java/multi-language CP snippets—**C++ only** [User-decided].
- No full code execution judge, test-case runner, or online IDE.
- No user accounts, authentication tables, cloud profile sync, or club leaderboards.
- No native iOS/Android App Store binaries (installable mobile-first PWA instead).
- No live scraping of Cloudflare-protected `codeforces.com` HTML pages or Japanese AtCoder editorials.

### Anti-Goals (What makes this a failure even if it technically works)
- **"TikTok brainrot" / 30-second trivia pacing [User-decided]:** Multiple-choice guessing or shallow syntax fill-in-the-blanks that feel busy without making you think.
- **Hollow "implement formula X" prompts [User-decided]:** Stripping away all problem premise so it feels like a sterile algorithm quiz instead of real problem solving.
- **Pedantic syntax grading:** Rejecting a sound algorithmic idea because the user wrote plain English instead of exact C++ syntax on a phone keyboard.
- **Everyone getting the same recycled puzzles [User-decided]:** Always serving the same 10 cached problems to every student instead of sampling randomly across the full bank.
- **Hallucinated or buggy solutions:** Teaching a student a wrong DP transition or claiming a valid alternative approach is wrong because it differs from the editorial.
- **Spoiler leaks:** Giving away the technique (topic badge) or rating (when Blind mode is on) before the player has thought about the problem.

---

## 3. Constraints

- **Mobile-first ergonomics:** Primary viewport is a phone (~375–430px wide) held on a couch. C++ snippets stay concise (~10–25 lines, short line lengths to minimize horizontal scrolling), and text input works cleanly with mobile keyboards and voice dictation.
- **Data sourcing & licensing:**
  - Codeforces' official API does not return problem statements, and scraping `codeforces.com` HTML triggers Cloudflare anti-bot blocks. Codeforces problems, ratings, tags, and human-written **editorials** (~60% coverage) are ingested from the open **CC-BY-4.0** `open-r1/codeforces` dataset on Hugging Face.
  - AtCoder difficulty estimates come from Kenkoooo's public JSON API (`problems.json` + `problem-models.json`), paired with **English problem statements** and **verified accepted C++ solutions** from the open **CC-BY-4.0 / Apache-2.0** `deepmind/code_contests` dataset (no Japanese editorials needed; avoids gated third-party scrapes).
  - Attribution links back to the original Codeforces and AtCoder problem URLs are always shown after a round.
- **Text-only puzzle eligibility:** Problems whose statements depend on images/diagrams or interactive protocols are filtered out during ingestion so every distilled brief is self-contained in text.
- **AI cost, Gemini free-tier quota & club scale [User-decided]:**
  - Runtime AI calls run on the **Gemini Developer API free tier**, with up to **~40 club students** potentially working a shared pack concurrently from one school Wi-Fi NAT IP.
  - Opening shared `/p/:id` or `/pack/:code` puzzles, tapping **Hint**, and tapping **Reveal** consume **zero** AI calls (all pre-stored in the database). Only fresh uncached puzzle generation and live coaching turns (`/attempt`) call Gemini.
  - Layered throttling protects free-tier quota without blocking school Wi-Fi: per-client anonymous session token limits, a NAT-tolerant per-IP ceiling sized for ~40 concurrent students, and a DB-backed global daily AI call cap (`DailyAIUsage` table so free-tier host restarts don't reset the budget), plus an in-process request queue with backoff and automatic failover from `gemini-3.8-flash` to `gemini-3.5-flash-lite` on 429 bursts.
  - Pack creation (`/packs/new`) is restricted via a lightweight shared passphrase (`PACK_ADMIN_PASSPHRASE` env var) for the ~5 club leads.
- **$0/month cloud hosting [User-decided]:** Local development uses zero-setup SQLite; production runs the containerized Django app on **Google Cloud Run** (Always Free tier in a supported US region, `max-instances=1` with multi-request concurrency so all ~40 club students share the in-process Gemini rate-limit queue with zero Redis, and Artifact Registry kept under its 0.5 GB Always Free cap), connected via `DATABASE_URL` to **Supabase Free Tier PostgreSQL** (Supavisor IPv4 pooler), with static/PWA files served directly via WhiteNoise.

---

## 4. Approaches Considered

Two puzzle-engine approaches were weighed (after ruling out **live scraping + cold AI solving** due to Cloudflare blocks and hallucination risk, and ruling out a **native mobile app** due to App Store friction for sharing club links):

1. **Approach 1 — Indexed Problem Bank + On-Demand AI Generation with Memoization Cache [Picked by user]**
   - Ingest real CF + AtCoder problems (ratings, tags, statements, and editorials or verified accepted C++ solutions) into the app database. On each draw, pick a random matching problem ID; if already cached for the current prompt version, serve it immediately, otherwise generate via Gemini and cache it. Stream/return live 2–3 turn Socratic coaching through the same backend.
   - *Trade-offs:* True random variety across thousands of real problems at any difficulty; pay AI tokens only when a problem is first drawn; iterate on prompts without batch-regenerating a static library; shared club links load instantly from DB. First-time draw of an uncached problem takes ~3–5s (hidden on subsequent rounds by background prefetching).

2. **Approach 2 — Pre-Baked Static Puzzle Library + Thin Serverless Coaching [Not picked]**
   - Offline batch job pre-generates 200–400 puzzles into static JSON; URLs encode pack IDs directly; thin serverless function runs coaching.
   - *Trade-offs:* Zero cold-generation latency, but fixed catalog, upfront generation cost before playtesting, and prompt tweaks require regenerating the entire batch.

Two Python stack options were also weighed (after ruling out Node/TypeScript/React because the owner's primary web experience is Python/Django):

1. **Django + HTMX + light vanilla JS [Picked by user]**
   - Single Python application: Django ORM (SQLite locally → Supabase Postgres in production), Django templates + HTMX partial swaps for smooth phone UX without page reloads, `google-genai` + `Pydantic` for Gemini calls, and light vanilla JS for `localStorage` stats and PWA installability. Zero Node/TypeScript/React build pipeline.
2. **FastAPI + React/Vite [Not picked]**
   - Adds a second language and JS frontend build system the owner hasn't used much, with little gameplay gain for a single-column mobile puzzle app.

---

## 5. Product & Gameplay Design

*(Tags: **[User-decided]** = explicitly chosen by the user; **[Architect's call]** = sensible defaults proposed for easy review.)*

### 5.1 Entry & Filters
- **Mobile-first installable PWA [Architect's call]:** Opens directly in mobile Safari/Chrome over HTTPS with a Web App Manifest + lightweight service worker so it installs cleanly to the home screen while keeping `/p/:id` and `/pack/:code` links one-tap shareable.
- **Modes & Filter controls:**
  - **Rated vs. Practice mode [User-decided: Lichess-style anti-farming]:**
    - **Rated mode (default):** Automatically draws random-topic puzzles near the player's current local rating (`your_rating ± 150`, widening cleanly to `±300` then full pool if all nearby problems have been seen) and updates local Elo (`K = 32`). Prevents Elo farming on easy custom ranges.
    - **Practice mode (Unrated):** Selecting any manual difficulty band, custom min–max range, or specific topic runs in **Practice (Unrated)**—still tracking daily streak, total solved, and history with zero Elo change.
  - **Difficulty (in Practice mode) [User-decided + Architect's call]:**
    - **`All ratings (Truly Random)` [User-decided]:** Draws from the entire problem bank across all ratings.
    - **Preset bands [Architect's call]:** Unified onto a CF-equivalent numeric scale—`Warm-up (800–1100)`, `Club Core (1100–1500)`, `Contest Solid (1500–1900)`, `Hard (1900–2300)`. Because Kenkoooo AtCoder difficulties sit ~400–500 points below equivalent Codeforces ratings in beginner/club tiers (e.g., beginner ABCs `< 400`, AtCoder `800` ≈ CF `1300`), ingestion stores both `raw_difficulty` and a CF-equivalent `normalized_difficulty`. Rated mode, preset bands, and solo Elo use `normalized_difficulty`, while badges display the authentic platform rating (`CF 1400`, `AtCoder 950 (Green)`).
    - **Custom min–max range:** Filters by `raw_difficulty` (native AtCoder scale) with a clear label when `Platform = AtCoder`, and by `normalized_difficulty` otherwise.
  - **Hide rating & platform badge ("Blind mode") [User-decided]:** Pre-puzzle toggle that conceals both the platform and difficulty rating during the puzzle so rating doesn't bias how you approach it—revealing them on the Resolution View.
  - **Platform:** `Both` (default), `Codeforces`, or `AtCoder`.
  - **Topic [User-decided: Full CF tag list + Option A AtCoder tagging]:** `Random` (default) or any of the **36 official non-interactive Codeforces tags**: `2-sat`, `binary search`, `bitmasks`, `brute force`, `chinese remainder theorem`, `combinatorics`, `communication`, `constructive algorithms`, `data structures`, `dfs and similar`, `divide and conquer`, `dp`, `dsu`, `expression parsing`, `fft`, `flows`, `games`, `geometry`, `graph matchings`, `graphs`, `greedy`, `hashing`, `implementation`, `math`, `matrices`, `meet-in-the-middle`, `number theory`, `probabilities`, `schedules`, `shortest paths`, `sortings`, `string suffix structures`, `strings`, `ternary search`, `trees`, `two pointers` (`interactive` is omitted because interactive problems are filtered out by Section 3). `Random` draws freely from both Codeforces and AtCoder. Selecting a specific topic pulls from Codeforces (official tags mapped 1:1) plus any AtCoder problems that already have tags—populated automatically at **zero extra API cost** via a `topics` field emitted during normal puzzle generation, or bulk-merged via an optional offline `import_tags` management command. If `AtCoder + Topic` currently has no tagged matches, the UI shows a brief explanation instead of failing silently.
  - **Code Language [User-decided]:** **C++ only** (no Python snippets or language toggle).

### 5.2 Anatomy of a Puzzle Screen
1. **Top bar:** Platform & difficulty badge (`CF 1500` or `AtCoder 950 (Green)`—hidden when Blind mode is enabled, showing `Blind Mode` instead), and attempt indicator (`Turn 1 of 3`). Topic tags are **hidden by default** in Random mode to avoid spoiling the algorithm **[Architect's call]**.
2. **Distilled Problem Brief [User-decided]:** 2–4 concise sentences that keep concrete problem context and premise (e.g., *"There are N cakes, a party starts at time X, and Y people each need..."*) along with key variable constraints (`N ≤ 2×10⁵`, `2s`), explicit test-case / sum-of-N bounds **only when** the original problem has multiple test cases, and an optional 1-line mini-example—never prescribing a required Big-O complexity, never bloated lore.
3. **Official Sample Test Cases [User-decided]:** Verbatim contest **Sample Input / Output** pairs (up to 3, sourced directly from `open-r1/codeforces` `examples` and `deepmind/code_contests` `public_tests` so answers are never hallucinated), paired with a concise 1–2 line plain-text **I/O Format** legend and an optional collapsed **`Sample explanation`** disclosure when Codeforces provides a `note`. No partial C++ skeleton or upfront guiding question (zero spoilers).
4. **Open-Ended Answer Composer [User-decided]:** Multi-line mobile text box accepting plain English, rough pseudocode, or math shorthand. No exact C++ syntax or variable-name matching required.
5. **Action controls [Architect's call]:**
   - **Submit** (evaluates the answer via HTMX without reloading the page)
   - **Hint** (reveals up to 2 progressive pre-stored hints: Hint 1 = technique/direction nudge; Hint 2 = structural clue toward the gap — **0 AI calls**)
   - **Reveal** (ends round cleanly, shows solution & takeaway — **0 AI calls**)

### 5.3 Socratic Coaching Loop (1–3 Minutes)
- **Max 3 attempts per puzzle [User-decided: 2–3 nudges]:**
  - **Attempt 1–2:**
    - If the core insight is algorithmically sound and fits the constraints (including valid alternative approaches that differ from the editorial!), status is **`solved`** → advance immediately to the Resolution View.
    - If partially right (`partial`) or off-track (`incorrect`), the coach replies in **1–3 concise sentences** targeting the exact missing piece, counterexample, or complexity bottleneck without giving away the answer, and invites the next attempt.
  - **Attempt 3:**
    - Either **`solved`** or a gentle final wrap-up transitioning automatically to the Resolution View so no round drags on forever.
- **Coaching thread:** Rendered inline right below the C++ snippet via HTMX so the player can glance back at the code and constraints while refining their answer.

### 5.4 Resolution View
Shown on `solved`, `revealed`, or after Attempt 3:
- **Outcome banner:** e.g., `Solved in 1 attempt`, `Solved in 2 attempts (1 hint)`, or `Solution Revealed`, plus rating delta (in solo mode) and the revealed platform/difficulty badge if Blind mode was enabled.
- **Solution Idea [User-decided: pure problem solving, no code]:** 3–5 concise sentences explaining the core observation, step-by-step algorithm, important edge cases, and time/space complexity (no C++ boilerplate).
- **Actions:**
  - **Original Problem Link:** Opens the official Codeforces or AtCoder problem URL in a new tab.
  - **Share Puzzle:** Copies `/p/:puzzleId` to clipboard (or triggers native mobile Web Share sheet).
  - **Report Issue:** One-tap flag (`bad_statement` / `wrong_solution` / `unclear_gap`) persisted in the DB so broken AI puzzles are excluded from future serving **[Architect's call]**.
  - **Next Puzzle:** Loads immediately from the background prefetch buffer (or draws a new memoized random puzzle).

### 5.5 Solo Progression (Zero Login)
Stored in `localStorage` on the player's phone **[User-decided: local rating/streaks, zero accounts]**:
- **Practice Rating [User-decided: starts at `800`, Rated mode only]:** Starts at `800` (matching the Codeforces rated problem floor) and adjusts **only** after **Rated mode** solo puzzles (auto-matched near `your_rating ± 150`, random topic) using a standard Elo update (`K = 32`) weighted by puzzle `normalized_difficulty`, attempts used, and hints used (reveals/failed Attempt 3 count as a loss; reported puzzles don't penalize rating; Practice mode & shared packs are always Unrated `±0`). Resettable anytime.
- **Streak & History:** Daily solve streak, total puzzles solved, and a local list of seen `source_problem_id`s (sent as an exclusion list on solo draws to prevent repeats) plus a simple History drawer to revisit past puzzles.

### 5.6 Shareable Puzzles & Club Mini-Packs
**[User-decided: Option 2 + officer passphrase for creation]**
- **Direct Puzzle Share (`/p/:puzzleId`):** Every generated puzzle is persisted in the DB under a short URL-safe ID (e.g., 8 chars). **A first-time visitor who opens `/p/:puzzleId` always starts from the clean, initial unsolved state (Turn 1 of 3)**—never seeing the sender's attempts or revealed solution **[User-decided]**. However, if *that visitor* has already attempted, solved, or revealed this puzzle on their own device, opening `/p/:puzzleId` restores **their own local history and resolution view** from `localStorage` (with a button to replay fresh if they want) **[User-decided]**.
- **Club Pack Builder (`/packs/new`):**
  - Protected by a shared officer passphrase (`PACK_ADMIN_PASSPHRASE` env var) for the ~5 club leads—zero user accounts or auth tables **[User-decided]**. (If unset in local dev, Pack Builder is open locally; in production, leads enter the passphrase once per browser session.)
  - Intentionally lean: set a pack title (e.g., *"Tuesday DP Warm-up"*), pick difficulty (including Blind mode option for the pack!), platform, optional topic, and puzzle count (`2` to `8`, default `4`).
  - Draws puzzles using the same memoized random selection, displays a compact preview where the lead can **Swap** any slot, and saves an **immutable** pack with a short link `/pack/:packCode` + one-tap Copy / Mobile Share button.
- **Club Pack Runner (`/pack/:packCode`):**
  - Public, zero-login access for all ~40 students.
  - Displays the pack title and progress (`Puzzle 2 of 4`), walking each student through the puzzles in order with their own local `localStorage` state (so refreshing Safari resumes cleanly).
  - Ends with a concise summary card (`Tuesday DP Warm-up — 3/4 Solved • 1.7 avg attempts`) + one-tap "Copy result" text summary for club chat **[Architect's call]**.

---

## 6. Architecture & Data Contracts

### 6.1 Django App & Module Boundaries
Single clean Python / Django project (`cp_trainer`) organized into focused modules so business logic and AI integration stay cleanly separated from Django views/HTTP:

1. **Django Models & Problem Bank (`trainer/models.py`, `trainer/problem_bank.py`, management commands):**
   - Models (Django ORM — runs on SQLite locally and Supabase PostgreSQL in production via `DATABASE_URL`):
     - `SourceProblem`: `external_id` (unique, e.g., `cf:1850F` or `ac:abc250_d`), `platform` (`codeforces` | `atcoder`), `title`, `url`, `statement`, `constraints_text`, `reference_solution` (CF editorial or verified accepted AtCoder C++ code), `raw_difficulty` (nullable int), `normalized_difficulty` (int), `topics` (JSON list of normalized tags), `is_eligible` (bool).
     - `Puzzle`: `id` (8-char URL-safe string PK), `source_problem` (FK, `1:N` so iterating `prompt_version` never breaks old `/p/:id` or `/pack/:code` links), `prompt_version` (str), `brief`, `focus_prompt`, `cpp_snippet`, `completed_cpp`, `hints` (JSON list of 2 strings), `takeaway`, `rubric` (JSON — server-only), `topics` (JSON list), `is_flagged` (bool), `created_at`.
     - `Pack` & `PackPuzzle`: `code` (short URL-safe PK), `title`, `blind_mode` (bool), `created_at`, ordered M2M/through table to `Puzzle`.
     - `PuzzleReport`: `puzzle` (FK), `reason` (`bad_statement` | `wrong_solution` | `unclear_gap`), `created_at`.
     - `DailyAIUsage`: `date` (PK), `generation_calls`, `coaching_calls` (persisted in DB so free-tier restarts never wipe the daily AI budget counter).
   - **Bundled starter seed (`python manage.py seed_starter` + auto-seed check):** Ships ~20 real, attributed CF & AtCoder problems across difficulties/topics inside the repo so local dev and tests work immediately offline.
   - **Bulk ingestion CLI (`python manage.py ingest`):**
     - Imports Codeforces problems from `open-r1/codeforces` (filtering to rows with non-empty `editorial` and `rating`, excluding image/interactive statements).
     - Imports AtCoder problems from `deepmind/code_contests` joined with Kenkoooo's `problems.json` + `problem-models.json` (filtering to rows with **English problem statements**, Kenkoooo difficulty rating, and verified accepted **C++ solutions**, excluding image/interactive statements).
     - Also includes `python manage.py import_tags <file.json>` to optionally merge offline-curated AtCoder tags (`external_id -> topics[]`) with zero runtime API cost.
   - **Memoized Random Selection [User-decided]:**
     1. Query `SourceProblem` matching filters (platform, difficulty band or `all`, topic if specified, `is_eligible=True`), excluding `source_problem_id`s in the player's seen list (and excluding any `source_problem` whose current-version puzzle was flagged broken).
     2. Pick **one random `SourceProblem`** uniformly from the eligible pool.
     3. Look up `Puzzle(source_problem=picked, prompt_version=CURRENT_PROMPT_VERSION, is_flagged=False)` in the DB:
        - **Cache hit:** return it immediately (0 AI calls!).
        - **Cache miss:** generate via Gemini, persist `Puzzle` (and backfill `SourceProblem.topics` if it was an untagged AtCoder problem), and return it!
     4. Club Pack Builder uses the exact same memoized random draw (excluding IDs already in the draft pack).

2. **AI Engine (`trainer/ai/`):**
   - Clean `LLMProvider` protocol (`generate_structured(prompt, system_instruction, response_model)`), keeping Gemini isolated behind one adapter and making tests 100% deterministic with a fake provider.
   - Default adapter uses the official Python **`google-genai`** SDK (`from google import genai`) with **Pydantic** structured output schemas (`response_schema=...`).
   - **Models [User-decided + Architect's call]:**
     - Primary: `GEMINI_MODEL` defaulting to **`gemini-3.8-flash`** (Free Tier supported).
     - Burst fallback on 429 rate-limit responses: `GEMINI_FALLBACK_MODEL` defaulting to **`gemini-3.5-flash-lite`** (Free Tier supported).
   - **Free-tier resilience:** Lightweight in-process concurrency semaphore/queue + jittered backoff + automatic primary → fallback failover on 429s so a 40-student club burst turns into a brief ~2–5s wait rather than hard errors.
   - **Pydantic Output Schemas:**
     - `GeneratedPuzzleSchema`: `brief`, `focus_prompt`, `topics` (1–3 tags from allowed list), `cpp_snippet`, `completed_cpp`, `hints` (exact length 2), `takeaway`, `rubric` (`core_insight`, `required_complexity`, `common_mistakes`, `valid_alternatives`).
     - `CoachReplySchema`: `status` (`"solved" | "partial" | "incorrect"`), `feedback` (1–3 concise sentences), `missed_aspect` (`"none" | "complexity" | "edge_case" | "logic" | "incomplete"`).
   - Validates every AI response strictly via Pydantic with 1 automatic retry on malformed/invalid output.

3. **Game Service (`trainer/services.py`):**
   - Orchestrates memoized random draw → puzzle generation/persistence → coaching turn evaluation → reveal & report handling → pack preview & publishing.
   - Keeps `rubric`, `completed_cpp`, and `takeaway` strictly server-side until `solved`, `revealed`, or Attempt 3 completes.
   - **Smart Prefetching:** Client triggers one background `POST /api/puzzles/prefetch` call *only after* the player engages with the current puzzle (first submit, hint, or reveal)—never on idle page loads.

4. **Views, HTMX Endpoints & Throttling (`trainer/views.py`, `trainer/throttling.py`):**
   - Clean server-rendered pages + HTMX partial/JSON endpoints:
     - `GET /health/` — Lightweight health check (`SELECT 1`) for Cloud Run and optional periodic pinging to prevent Supabase's 7-day inactivity pause
     - `GET /` — Play home (compact filter bar + active puzzle card + coaching area)
     - `GET /p/<puzzle_id>` — Direct shared puzzle (server always serves the safe unsolved puzzle; client restores the visitor's own saved history/resolution from `localStorage` if they already played it)
     - `GET /packs/new` — Officer Pack Builder (passphrase-gated when `PACK_ADMIN_PASSPHRASE` is set)
     - `GET /pack/<pack_code>` — Public Club Pack Runner
     - `POST /api/puzzles/next` — Memoized random draw matching filters & excluding seen IDs
     - `POST /api/puzzles/<id>/attempt` — Evaluates player's attempt (1–3), returns coaching HTML/JSON (plus solution payload only on `solved` or Attempt 3)
     - `POST /api/puzzles/<id>/hint` — Returns Hint 1 or Hint 2 from DB (0 AI calls)
     - `POST /api/puzzles/<id>/reveal` — Returns `completed_cpp`, `takeaway`, platform/rating (if Blind mode), and original problem URL from DB (0 AI calls)
     - `POST /api/puzzles/<id>/report` — Records quality report flag
     - `POST /api/packs/preview` & `POST /api/packs` — Passphrase-gated preview/swap & immutable pack publish
   - Layered throttling on AI-calling endpoints (`next`, `attempt`, `packs/preview`): per-client anonymous session cookie/token + NAT-tolerant per-IP ceiling (sized for ~40 club users behind one school Wi-Fi IP) + `DailyAIUsage` global daily budget cap.

5. **Frontend (`trainer/templates/`, `trainer/static/`):**
   - Mobile-first dark-mode UI (`max-width: 640px` centered on desktop, full-bleed on phones), built with Django templates, **HTMX** (zero page reloads on submit/hint/reveal/next), lightweight **Highlight.js** (or Prism.js) for C++ syntax highlighting, and small vanilla JS for `localStorage` (rating, streak, history, seen IDs, pack progress), Web Share/clipboard copy, and PWA manifest/service worker.
   - Static files served directly by Django via **WhiteNoise**—no separate CDN or frontend build tool required.

### 6.2 Key Security & Reliability Invariants
- `completed_cpp`, `takeaway`, and `rubric` are **never** rendered in initial HTML or API puzzle payloads—only returned when the round ends (`solved`, `revealed`, or Attempt 3).
- Visiting `/p/:puzzleId` never exposes another user's attempts or leaks the solution from the server to a new visitor; if the current visitor already played/solved that puzzle on their device, the client restores their own saved history (and earned solution/takeaway) from `localStorage` with an option to replay fresh.
- Published packs (`/pack/:packCode`) are immutable once saved.
- `PACK_ADMIN_PASSPHRASE` check uses constant-time comparison (`secrets.compare_digest`).
- All AI calls enforce strict timeouts and graceful error/retry messages in the UI without losing the player's typed draft or hurting their streak.
- Automated tests (`pytest` / Django test runner) use a deterministic fake `LLMProvider` so all tests run fast and offline, covering: memoized random selection & exclusions, AtCoder difficulty normalization, Pydantic schema validation, coaching attempt limits & solution non-leakage, passphrase gating, throttling/budget caps, and end-to-end Django view/HTMX flows.

---

## 7. Implementation Details & Hosting Setup

Since the owner wants full visibility into the remaining implementation choices, here is the exact planned setup (all standard Python/Django conventions, easily adjustable):

- **Database & $0/month Hosting Plan:**
  - **Local dev:** Zero-config SQLite (`db.sqlite3`) via Django's default settings.
  - **Production DB ($0/month) [User-decided]:** **Supabase Free Tier PostgreSQL** (500 MB free storage—plenty for thousands of problems, cached puzzles, and packs). Configured by setting a single `DATABASE_URL` env var (`dj-database-url` + `psycopg[binary]`, using Supabase's IPv4-compatible pooler connection string). Note: Supabase pauses free databases after 7 days of zero traffic, which is easily prevented with a free external ping (e.g., `cron-job.org`) hitting `GET /health/` every few days.
  - **Production Web Host ($0/month) [User-decided]:** **Google Cloud Run** (Always Free tier: 2M requests/mo, 180k vCPU-sec, 360k GB-sec in supported US regions such as `us-central1`, plus 0.5 GB Always Free Artifact Registry). Packaged in a lean `Dockerfile` (Gunicorn + WhiteNoise) listening on `$PORT`, deployed via **GitHub Actions** with `min-instances=0` (scales to zero when idle; ~2–5s wake-up), `max-instances=1`, and `concurrency=80` (so all ~40 concurrent club students share one container and the in-process Gemini queue works without Redis), plus image-cleanup policy to stay under the 0.5 GB Artifact Registry limit. Includes step-by-step GCP Cloud Run + Supabase + GitHub Actions deployment instructions in the README (and the same `Dockerfile` remains portable to an always-on Linux/OCI VM if ever desired).
- **Exact Libraries:**
  - `django` (web framework, ORM, templates, migrations, CLI management commands)
  - `google-genai` (official Google Gemini Python SDK)
  - `pydantic` (strict AI JSON output validation + structured schema enforcement)
  - `dj-database-url` + `psycopg[binary]` (seamless SQLite ↔ Supabase Postgres switching)
  - `whitenoise` + `gunicorn` (production static serving & WSGI server)
  - Frontend (no Node/npm required): vendored or CDN **HTMX** + **Highlight.js** (C++ only) + clean custom mobile-first dark CSS + vanilla JS.
- **Minor Tuning Constants (kept in one small config module so you can tweak anytime):**
  - Exact system prompt wording for the Puzzle Generator and Socratic Coach (following the grounded-premise, C++-only, anti-spoiler rules above).
  - Exact Elo K-factor (`K = 32` default) and AtCoder→CF calibration formula.
  - Exact visual palette, typography, and PWA icons (dark-mode, high-contrast mobile-first design).
