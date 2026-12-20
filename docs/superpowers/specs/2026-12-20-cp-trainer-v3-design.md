# CP Trainer — Design Specification (v3)

**Date:** 2026-12-20  
**Status:** Implemented (`feat/cp-trainer-v3`)  
**Supersedes:** [2026-12-07-cp-trainer-design.md](2026-12-07-cp-trainer-design.md)

---

## 1. Intent & Why

Competitive programming practice usually demands a 15–60 minute unbroken block: reading a long contest statement, setting up I/O boilerplate, wrestling with implementation details, and debugging edge cases. When you're sitting on the couch with your phone for 5–15 minutes, that friction stops you from practicing at all.

**CP Trainer** is a phone-first, AI-backed competitive programming puzzle trainer that turns real Codeforces and AtCoder problems into focused **1–3 minute** pure problem-solving drills. It renders verbatim official problem statements, constraints, and official sample test cases with **0 AI calls** to open any puzzle, and evaluates open-ended algorithmic reasoning (plain English, rough pseudocode, or math shorthand) with a Socratic AI coach in up to 3 turns.

**Primary audiences & motivations:**
1. **Trainees (personal solo practice + club members):** Zero-friction guest play on any phone, plus optional accounts so trainees can sync their Elo rating, solved count, seen problem list, puzzle history, and club pack progress across phones, laptops, and browsers without losing progress.
2. **Club Leads / Admins:** A dedicated `/club/` workspace to curate and publish shareable **Club Mini-Packs**, create and approve club trainee accounts (`is_approved_by_club`), and contribute new trainee or admin features independently in the repo without stepping on each other's code.
3. **Superadmin (owner):** Full governance over Admin roles, permanent account deletion, live AI Safe Mode and club-only quota cutoffs, public registration pauses, daily AI budget overrides, and live database storage monitoring.

---

## 2. Goals, Non-Goals, and Anti-Goals

### Goals
- **Genuine algorithmic thinking in 1–3 minutes:** Open-ended reasoning in plain English, pseudocode, or math shorthand — no boilerplate typing or trivia guessing.
- **Instant 0-AI-call puzzle opening & faithful statements:** Render verbatim Codeforces/AtCoder statements, limits, I/O specs, diagrams, and official sample test cases directly from the database so puzzles load immediately and no rule or edge-case caveat is dropped.
- **Short Socratic coaching (up to 3 turns):** Challenge partial or flawed ideas with concrete counterexamples or complexity checks grounded in real Codeforces editorials or verified accepted AtCoder C++ solutions.
- **Guest-friendly access + cross-device account sync (Option A):** Anyone can still open `/`, `/p/:id`, or `/pack/:code` immediately with `localStorage` fallback; signing up or logging in switches to DB-synced progress with an explicit, previewed one-click import for existing browser progress.
- **Clear 3-tier role governance (1:1 Django `User`):** Clean separation between **Trainees** (with `is_approved_by_club`), **Club Leads / Admins**, and the **Superadmin**, retiring the legacy shared officer passphrase.
- **Contributor-friendly modular architecture:** Separate `accounts`, `trainer`, and `club_admin` Django apps with a strict one-way dependency DAG so leads can add trainee features without touching admin code and vice versa.
- **Lean database footprint (0.5 GB free-tier Postgres friendly):** Custom 1:1 `User` model (no separate Profile table), `signed_cookies` sessions + `CookieStorage` messages (zero `django_session` or `django_admin_log` tables), compact `UserPuzzleProgress` rows without duplicated text or chat transcripts, and a 1-row `SiteControl` singleton.

### Non-Goals
- No partial C++/Python code skeletons, code execution judge, test-case runner, or online IDE.
- No daily streaks or gamified trivia loops.
- No Django built-in `/admin` site as the club UI (`django.contrib.admin` is omitted to avoid `django_admin_log` bloat and keep mobile-first UX consistent).
- No native iOS/Android App Store binaries (installable mobile-first PWA instead).
- No live scraping of Cloudflare-protected `codeforces.com` HTML pages or Japanese AtCoder editorials.
- No web UI for running heavy bulk problem ingestion (kept strictly CLI-only).

### Anti-Goals
- **30-second trivia / multiple-choice guessing** that feels busy without exercising algorithmic intuition.
- **Pedantic syntax grading** that rejects a sound algorithmic idea typed on a phone keyboard.
- **Recycled static problem pools** serving the same handful of problems instead of sampling uniformly across the full bank.
- **Spoiler leaks:** Showing topic tags or difficulty ratings (when Blind mode is on) before the player finishes thinking, or exposing `takeaway` before resolution.
- **Shared-laptop data contamination:** Silently merging leftover browser `localStorage` into whichever account logs in next.
- **DB bloat from auth/history overhead:** Storing unpruned session rows, admin logs, or redundant coaching transcripts per user.

---

## 3. Constraints

- **Mobile-first ergonomics:** Primary viewport is ~375–430px wide. Top navigation brand stays unwrapped (`flex-shrink: 0; white-space: nowrap`), KaTeX math and samples stay scrollable without horizontal page overflow, and auth/admin forms use proper mobile autofill attributes without jarring `autofocus` jumps.
- **Data sourcing & licensing:**
  - Codeforces problems, ratings, tags, samples, and editorials come from the open **CC-BY-4.0** `open-r1/codeforces` dataset (with note/statement repairs from `deepmind/code_contests`).
  - AtCoder difficulty ratings come from Kenkoooo's public JSON API (`problems.json` + `problem-models.json`), paired with English statements and verified accepted C++ solutions from `deepmind/code_contests` (CC-BY-4.0 / Apache-2.0).
  - Problem diagrams are backfilled from the MIT-licensed `likaixin/MMCode` archive.
  - Interactive problems are excluded; attribution links back to original Codeforces/AtCoder URLs are always shown upon resolution.
- **AI cost, lazy caching & club scale:**
  - Runtime AI calls use the **OpenAI Responses API** (`openai` Python SDK) with Pydantic structured outputs, defaulting to **`gpt-5.6-terra`** (`OPENAI_MODEL`, with optional `OPENAI_BASE_URL`).
  - **0 AI calls** to open any solo puzzle, `/p/:id`, `/pack/:code`, or preview/swap/publish a Club Pack.
  - **Lazy per-puzzle caching:** Hints (`low` reasoning effort) generate once on the first Hint tap and cache on `Puzzle.hints`; takeaways + untagged AtCoder `SourceProblem.topics` backfill (`low` on Reveal, or combined in the same `medium` coaching call on resolution) cache on `Puzzle.takeaway`. Subsequent visitors consume 0 AI calls.
  - **NAT-safe throttling + live Superadmin cutoffs:** Sized for ~40 concurrent club students behind one school Wi-Fi IP via in-process sliding-window limits (keyed by `user:<id>` when authenticated or `client:<cookie>` when guest + per-IP ceiling), DB-backed `DailyAIUsage` global budget cap (overridable live via `SiteControl`), and live `open` / `club_only` / `safe_mode` switches. All 0-AI draws and cached hints/reveals stay available even under cutoffs or full Safe Mode.
- **Storage budget (0.5 GB PostgreSQL ceiling):**
  - Zero `django_session` or `django_admin_log` tables.
  - `accounts.User` holds `seen_source_ids` capped at 500 ints (~2 KB max/user).
  - `trainer.UserPuzzleProgress` stores ~120 bytes/row (no chat transcripts, no duplicated statements/hints/takeaways, no separate `UserPackProgress` table). Even 1,000 trainees × 250 puzzles occupies ~30–40 MB (< 8% of 0.5 GB).

---

## 4. Key Architectural Decisions

1. **Codebase Separation (`1A` — Three Focused Django Apps):**
   - Chose three apps (`accounts`, `trainer`, `club_admin`) over a single monolithic `trainer` app with view submodules so club leads contributing to trainee features or admin tools have separate models, migrations, URLs, templates, and tests with minimal merge conflict surface.
   - Strict one-way dependency DAG: `accounts` ← `trainer` ← `club_admin`. `accounts` imports nothing from `trainer` or `club_admin`; `trainer` imports nothing from `club_admin`; `club_admin` imports `accounts`, `trainer.services`, and `trainer.request_parsing` (never `trainer.views`).
2. **Database Design (`2A` — 1:1 Custom `User`, Cookie Sessions & Compact Progress Sync):**
   - Chose `AUTH_USER_MODEL = "accounts.User"` (`AbstractUser` subclass) over default `auth.User` + separate `UserProfile` table to keep a true 1:1 Django user mapping with zero extra profile JOINs.
   - Chose `signed_cookies` sessions + `CookieStorage` messages over DB-backed sessions to eliminate `django_session` storage/writes, pairing them with a 2-byte `User.session_epoch` field mixed into `get_session_auth_hash()` so deactivation permanently revokes pre-existing cookies even after later reactivation.
   - Chose compact `UserPuzzleProgress` (outcomes, attempt counts, hints used, clamped Elo delta, timestamps) over storing full AI coaching chat transcripts across devices (~10–20× smaller DB footprint).
3. **Stack:** Django 5 + HTMX + KaTeX + vanilla JS + WhiteNoise (zero Node/React build pipeline; SQLite locally, PostgreSQL via `DATABASE_URL` in production).

---

## 5. Product & Gameplay Design

### 5.1 Modes, Filters & Puzzle Flow
- **Rated vs. Practice mode:**
  - **Rated mode (default):** Auto-draws random-topic puzzles near or slightly above the player's current Elo (`[max(800, rating - 50), rating + 150]`, widening to `[-100, +300]` then full pool if exhausted) and updates Elo (`K = 32`, floor `800`) weighted by puzzle `normalized_difficulty`, attempts (`1: 1.0`, `2: 0.75`, `3: 0.5`), and hints used (`-0.15` each, floored at `0.1`; reveals/failed Turn 3 score `0.0`). Prevents Elo farming on easy custom filters.
  - **Practice mode (Unrated):** Manual difficulty preset (`All ratings`, `Warm-up 800–1100`, `Club Core 1100–1500`, `Contest Solid 1500–1900`, `Hard 1900–2300`), custom CF-scale min–max range (internally converted for AtCoder via `cf_to_atcoder_difficulty`), platform (`Both`, `Codeforces`, `AtCoder`), and any of the **36 official non-interactive Codeforces tags** (`Random` draws from both platforms; AtCoder problems gain tags lazily at zero extra API cost on resolution or via `import_tags`).
- **Blind mode:** Pre-puzzle toggle hiding platform, rating, and title (`Problem`) until resolution.
- **Puzzle Screen & Socratic Loop:** Verbatim statement + limits + official sample test cases + optional collapsed sample explanation → open-ended composer (up to 3 turns) + **Hint** (2 progressive cached hints) + **Reveal** → **Resolution View** showing outcome, Elo delta, cached `Solution Idea` takeaway, original problem link, Share button (`/p/:id`), Report Issue flag, and Next Puzzle.

### 5.2 Guest vs. Synced Account Progression
- **Guests (anonymous):** All stats (`rating`, `totalSolved`, `seenSourceIds`, `puzzleHistory`, `packProgress`) persist in `localStorage` (`cp_trainer_state_v1`), preserving instant zero-login access to `/`, `/p/:id`, and `/pack/:code`.
- **Authenticated users (Trainees, Admins, Superadmin):**
  - DB is the single source of truth — `localStorage` is completely ignored during gameplay and `DOMContentLoaded` so shared browsers never mix users.
  - Draws ignore client-supplied `player_rating`/`exclude_source_ids` and read directly from `User`, appending drawn `source_problem_id` to `User.seen_source_ids` (cap 500).
  - Resolutions persist atomically via `record_user_puzzle_resolution`: stores actual **clamped** `elo_delta` (`next_rating - prev_rating`), updates `#nav-rating-val` via top-level HTMX OOB swap, and is idempotent on replay (`?fresh=1` displays `Already recorded` and never double-scores or downgrades pack slots).
  - Reporting a broken rated loss refunds the exact clamped negative `elo_delta` once (`reported=True`) and emits an OOB `#nav-rating-val` update.
  - Opening `/p/:id` or `/pack/:code` restores the user's synced resolution, cached hints used, and pack dots/summary (auto-resuming to the first incomplete pack slot when `?i=` is omitted), with a **Replay fresh** link preserving `i=` and `blind=`.
  - **Explicit Local-to-Account Import:** When signed in on a browser that still has unsynced guest `localStorage` progress, both the History dialog and `/accounts/settings/` show an explicit import box previewing the browser's **Elo rating**, **problems solved**, and **recorded puzzle count** alongside a shared-device warning, an **Import** button (`POST /api/me/import-local`, strictly clamped server-side, marking imported rows non-refundable, clearing `localStorage` only after `{"ok": true}`), and a **Discard browser data** button.

### 5.3 Three-Tier Roles & `/club/` Admin Workspace
- **Trainee (`is_staff=False, is_superuser=False`):**
  - Normal gameplay, History dialog (`/api/me/*`), and self-service Account Settings (`/accounts/settings/`: update display name/email, change password without `autofocus` scroll jump, reset rating, clear seen list, logout).
  - `is_approved_by_club` defaults to `False` on public signup (`Public Account` badge) and becomes `True` (`Approved Club Member`) when approved or created by a Club Lead / Superadmin.
  - Never sees `Club Admin` navigation links; all `/club/*` routes return `403`.
- **Club Lead / Admin (`is_staff=True, is_superuser=False`):**
  - Full Trainee capabilities plus `/club/` workspace:
    - **Overview (`/club/`):** 3 club metrics (`Approved Trainees`, `Public Accounts`, `Club Packs`), AI mode badge, quick links, and recent packs. (`Today's AI Calls` and `System` are Superadmin-only.)
    - **Club Packs (`/club/packs/` & `/club/packs/new`):** Paginated pack list with creator attribution (`@username` or `Legacy`) and copyable `/pack/:code` links, plus the Pack Builder (2–8 puzzles, platform, preset or custom min–max range, multi-tag OR checkboxes, Blind mode toggle, slot swap, and immutable publish).
    - **User Management (`/club/users/`):** Searchable, filterable (`All`, `Approved Club`, `Public / Unapproved`, `Admins`, `Inactive`), paginated (50/page) user cards. Club Leads can create Trainee accounts, toggle Trainee `is_approved_by_club`, deactivate/reactivate Trainees, and reset Trainee passwords — and are strictly blocked (`403`) from modifying Admins, promoting/demoting roles, permanently deleting accounts, or accessing `/club/system/`.
- **Superadmin (`is_superuser=True, is_staff=True`):**
  - Everything a Club Lead can do, plus:
    - `Today's AI Calls` metric card on `/club/` Overview.
    - Full Admin lifecycle on `/club/users/`: create Club Admins, promote Trainee → Admin (auto-setting `is_approved_by_club=True`), demote Admin → Trainee, deactivate/reactivate/reset password on Admins, and permanently delete any non-superuser account (with self-lockout and other-superuser protection).
    - **System Controls (`/club/system/`):**
      1. Live 3-state **AI Access Mode** (`open`, `club_only`, `safe_mode`).
      2. Live **Public Signup toggle** (`allow_public_signup`).
      3. Live **Daily AI Budget override** (`0` to `2,147,483,647`, blank = env `DAILY_AI_BUDGET`).
      4. **Quota & 0.5 GB Storage Health card:** Today's coaching/generation AI calls vs. effective budget, mutually exclusive account counts (`superadmin + admin + approved_trainees + unapproved_trainees == total_users`), table row counts, and live DB size (`pg_database_size` on PostgreSQL / file size on SQLite) against the 500 MB cap.

---

## 6. Architecture & Data Contracts

### 6.1 App Layout & Dependency DAG

```text
config/            Django settings, root URL routing, WSGI
accounts/          Custom User, SiteControl, auth forms/views/decorators, ensure_superadmin
trainer/           Problem bank, AI engine, gameplay services, UserPuzzleProgress sync, trainee UI
club_admin/        Isolated /club/ workspace (packs, users, superadmin system controls)
```

- **Dependency direction:** `accounts` ← `trainer` ← `club_admin` (plus `club_admin` → `accounts`). Zero circular imports; `club_admin` never imports `trainer.views`.

### 6.2 Database Models
- **`accounts/models.py`:**
  - `User(AbstractUser)`: `is_approved_by_club` (indexed bool), `elo_rating` (`PositiveSmallIntegerField`, default `800`), `total_solved` (`PositiveIntegerField`, default `0`), `session_epoch` (`PositiveSmallIntegerField`, default `0`), `seen_source_ids` (`JSONField`, capped at 500 ints). Properties: `is_club_admin`, `has_club_access`, `role_label`.
  - `SiteControl`: `id=1` PK, `ai_access_mode` (`open` | `club_only` | `safe_mode`), `allow_public_signup` (bool), `daily_ai_budget_override` (nullable int), `updated_by` (nullable FK), `updated_at`.
- **`trainer/models.py`:**
  - `SourceProblem`, `Puzzle`, `Pack` (with nullable `created_by` FK to `AUTH_USER_MODEL`), `PackPuzzle`, `PuzzleReport`, `DailyAIUsage`.
  - `UserPuzzleProgress`: `user` (FK), `puzzle` (FK), `outcome_kind` (`solved` | `failed` | `revealed`), `attempt_number` (0..3), `hints_used` (0..2), `is_rated` (bool), `elo_delta` (clamped `SmallIntegerField`), `reported` (bool), `updated_at`; unique on `(user, puzzle)` and indexed on `(user, -updated_at)`.

### 6.3 Routes & HTTP Contracts
- **Accounts (`accounts/urls.py`, mounted at `/accounts/`):**
  - `GET/POST /accounts/login/`, `GET/POST /accounts/signup/`, `POST /accounts/logout/`, `GET/POST /accounts/settings/` (`action` discriminator: `update_profile`, `change_password`, `reset_rating`, `clear_seen`).
- **Trainee (`trainer/urls.py`, mounted at `/`):**
  - Pages & PWA: `GET /health/`, `GET /`, `GET /p/<puzzle_id>`, `GET /pack/<pack_code>`, `GET /manifest.webmanifest`, `GET /sw.js`.
  - Gameplay APIs: `POST /api/puzzles/next`, `POST /api/puzzles/<id>/attempt`, `POST /api/puzzles/<id>/hint`, `POST /api/puzzles/<id>/reveal`, `POST /api/puzzles/<id>/report`.
  - Synced trainee APIs: `GET /api/me/history`, `POST /api/me/reset-rating`, `POST /api/me/clear-seen`, `POST /api/me/import-local` (JSON).
- **Club Admin (`club_admin/urls.py`, mounted at `/club/`):**
  - `GET /club/`, `GET /club/packs/`, `GET /club/packs/new`, `POST /club/api/packs/{preview,swap}` & `POST /club/api/packs`.
  - `GET /club/users/`, `POST /club/users/create`, `POST /club/users/<id>/{approval,active,reset-password}` (Club Admin+), `POST /club/users/<id>/{role,delete}` (Superadmin only).
  - `GET/POST /club/system/` (Superadmin only).

### 6.4 Key Security, Concurrency & Reliability Invariants
- **Authorization enforced in services, not templates:** `club_admin/services.py` enforces role boundaries, self-lockout protection, and superuser immutability regardless of HTTP caller; decorators sit outer to HTTP method decorators so unauthenticated `POST` and HTMX calls return `403` (never `302` to POST-only URLs).
- **Permanent session revocation without DB sessions:** `User.get_session_auth_hash()` hashes both `password` and `session_epoch`. Deactivating a user increments `session_epoch` and resetting a password changes `password`, immediately invalidating existing signed cookies on the next request even if later reactivated.
- **Lock ordering & partial updates:** All account and progress mutations lock `User` via `select_for_update()` before touching `UserPuzzleProgress` and save with explicit `update_fields=[...]` so concurrent gameplay or profile saves never clobber concurrent admin deactivation or approval updates.
- **HTMX & OOB hygiene:** Top-level OOB `#nav-rating-val` swaps are never nested inside `resolution_card.html`; `htmx:beforeSwap` swaps `400/403/404/429/503` banners cleanly without dropping typed drafts; `CookieStorage` flash messages are never emitted on HTMX partial responses; `htmx:configRequest` injects `hints_used` on attempt/reveal requests.
- **No solution leakage or Elo farming:** `takeaway` is never rendered before resolution; clamped `elo_delta` prevents floor-refund farming; imported local progress rows are clamped and marked non-refundable (`reported=True`).
- **Offline deterministic tests:** `pytest` uses `FakeLLMProvider` and covers account invariants, signed-cookie revocation, progress sync, local import validation, AI cutoffs, RBAC matrices, and end-to-end HTMX flows.
