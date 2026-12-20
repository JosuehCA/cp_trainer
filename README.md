# CP Trainer

A phone-first, AI-backed competitive programming puzzle trainer built with **Django 5 + HTMX + OpenAI Responses API (`gpt-5.6-terra`)**. It turns real Codeforces and AtCoder problems into focused **1–3 minute** pure problem-solving drills—opening any puzzle instantaneously from the database with **0 AI calls** and evaluating your algorithmic reasoning (plain English, pseudocode, or math shorthand) with Socratic coaching in up to 3 turns.

## Key Features

- **Instant 0-AI-call puzzle opening:** Renders verbatim official Codeforces & AtCoder problem statements, constraints, diagrams, KaTeX math, and official sample test cases directly from the DB.
- **Socratic AI coaching & lazy caching:** Evaluates your idea in 1 LLM call per turn (up to 3 turns). Progressive hints (2) and conceptual takeaways are generated lazily on first demand and cached per puzzle so all subsequent visitors consume **0 AI calls**.
- **Rated, Practice & Blind modes:**
  - **Rated** auto-matches random-topic puzzles near your Elo (starts at `800`, `K = 32`) to prevent rating farming.
  - **Practice** lets you drill preset bands, custom CF-scale min–max ranges, or any of the 36 official non-interactive Codeforces tags.
  - **Blind mode** hides platform, title, and rating badges until resolution.
- **Guest play + cross-device account sync:** Play immediately with zero login (browser `localStorage`), or sign up / log in to sync your Elo, solved count, seen list, puzzle history, and club pack progress across devices—with an explicit, previewed one-click import for existing browser progress.
- **3-tier roles & isolated `/club/` Admin workspace:**
  - **Trainees** play, sync progress, manage their own account settings (`/accounts/settings/`), and carry an `is_approved_by_club` flag distinguishing approved club members from public signups.
  - **Club Leads (Admins)** get everything a Trainee can do plus `/club/` tools: creating immutable shareable **Club Mini-Packs** (`/club/packs/new`, `/pack/<code>`), viewing published packs, and creating/approving/deactivating/resetting passwords for Trainee accounts.
  - **Superadmin** gets full Admin capabilities plus Admin role governance, permanent account deletion, live AI Safe Mode & club-only quota cutoffs (`open` / `club_only` / `safe_mode`), public signup toggle, daily AI budget override, and live quota & database storage health monitoring (`/club/system/`).

---

## Roles & Access Matrix

| Role | Django Flags | Capabilities |
|---|---|---|
| **Guest** | Anonymous | Solo play, `/p/<id>`, `/pack/<code>` using local browser storage (`localStorage`). |
| **Trainee** | `is_staff=False, is_superuser=False` | Synced Elo, history, pack progress, self-service `/accounts/settings/`. Tagged with `is_approved_by_club` (`False` on public self-signup). |
| **Club Lead (Admin)** | `is_staff=True, is_superuser=False` | Full Trainee flow + `/club/` Overview, Club Pack Builder & pack list, and Trainee account management (create, approve, deactivate, reset password). |
| **Superadmin** | `is_superuser=True, is_staff=True` | Full Admin flow + Admin create/promote/demote/deactivate/delete, `Today's AI Calls` overview metric, and `/club/system/` live AI cutoffs, signup toggle, budget override, and DB size health. |

---

## Local Quickstart

Requires Python 3.12+. Uses zero-config SQLite locally (`db.sqlite3`) and supports PostgreSQL via `DATABASE_URL`.

```bash
# 1. Create virtualenv and install dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 2. Configure environment
cp .env.example .env
# Set OPENAI_API_KEY in .env (default model: gpt-5.6-terra; optional OPENAI_BASE_URL)

# 3. Migrate, seed the 20 bundled CF/AtCoder starter problems, create a Superadmin, and run
python manage.py migrate
python manage.py seed_starter
python manage.py createsuperuser
python manage.py runserver
```

Open `http://127.0.0.1:8000` on your laptop (or phone over local Wi-Fi via `python manage.py runserver 0.0.0.0:8000`).

### Running Tests (100% offline, zero OpenAI calls)

```bash
pytest -v
```

---

## Expanding the Problem Bank (`ingest` & `import_tags`)

The starter seed ships 20 real attributed Codeforces & AtCoder problems so local dev works offline immediately. To pull hundreds or thousands more real problems:

```bash
# Codeforces problems with editorials (open-r1/codeforces, CC-BY-4.0)
python manage.py ingest --source codeforces --limit 500

# Repair CF sample explanations / statements from deepmind/code_contests
python manage.py ingest --source codeforces-notes --limit 500

# AtCoder problems with English statements + verified C++ AC solutions
# (deepmind/code_contests joined with Kenkoooo difficulty models)
python manage.py ingest --source atcoder --limit 500

# Backfill problem/sample diagrams (MIT-licensed likaixin/MMCode via HTTP Range requests)
python manage.py ingest --source images

# Or run all sources together:
python manage.py ingest --source all --limit 500
```

You can also ingest local JSONL dumps (`--cf-file`, `--atcoder-file`, `--mmcode-file`) or merge offline-curated AtCoder tags (`external_id -> list[str]`):

```bash
python manage.py import_tags my_atcoder_tags.json
```

---

## How It's Built (Architecture)

CP Trainer is split into **three cleanly separated Django apps** with a strict one-way dependency direction (`accounts` ← `trainer` ← `club_admin`) so contributors working on trainee gameplay and contributors building club lead tools rarely touch the same files:

```text
config/       Settings, root URL routing, WSGI
accounts/     1:1 custom User, singleton SiteControl, auth flows, HTMX/JSON role guards
trainer/      Problem bank, AI engine, gameplay & sync services, trainee views/templates/JS
club_admin/   Isolated /club/ workspace (Club Packs, User Management, Superadmin System Controls)
```

### Module Breakdown

- **`accounts/`**
  - `models.py` — 1:1 `User(AbstractUser)` carrying `is_approved_by_club`, `elo_rating`, `total_solved`, `session_epoch` (mixed into `get_session_auth_hash()` so deactivation permanently invalidates signed cookies even after reactivation), and capped `seen_source_ids` (≤ 500 ints). Also defines the single-row `SiteControl` table for live runtime switches (`ai_access_mode`, `allow_public_signup`, `daily_ai_budget_override`).
  - `decorators.py` — `@api_login_required`, `@club_admin_required`, and `@superadmin_required` with HTMX-safe (`403` inline banner + `HX-Retarget`) and JSON-safe (`401`) error handling.
  - `views.py` & `forms.py` — Login, signup (respecting `allow_public_signup`), POST-only logout, and self-service `/accounts/settings/`.
  - `management/commands/ensure_superadmin.py` — Optional idempotent superadmin bootstrap from environment variables.
- **`trainer/`**
  - `models.py` & `problem_bank.py` — `SourceProblem`, `Puzzle`, `Pack`, `PackPuzzle`, `PuzzleReport`, `DailyAIUsage`, and compact `UserPuzzleProgress` (stores outcome, attempts, hints used, and clamped Elo delta without duplicating statement/hint/takeaway text or chat transcripts; pack progress joins `PackPuzzle` × `UserPuzzleProgress`).
  - `progress_services.py` — Atomic `select_for_update()` Elo sync, idempotent replay, single-refund reporting, pack auto-resume/restore, and strictly validated/clamped local-to-account import (`/api/me/import-local`).
  - `request_parsing.py` — Pure filter/query form parsers shared cleanly with `club_admin` without view coupling.
  - `ingestion.py` & `statement_formatter.py` — Deterministic dataset parsers, AtCoder→CF difficulty calibration, and mobile HTML/KaTeX statement formatting.
  - `ai/` — `LLMProvider` protocol, strict Pydantic output schemas (`HintsSchema`, `TakeawaySchema`, `CoachReplySchema`, `CoachReplyWithTakeawaySchema`), grounded Socratic prompts, and `OpenAIProvider` (Responses API with concurrency semaphore, 1 schema retry, and `INFO` token usage logging).
  - `services.py` & `throttling.py` — 0-AI-call memoized random draws and pack preview/swap, single-call coaching + lazy caching, NAT-tolerant layered rate limiting (~40 concurrent students on one school Wi-Fi IP), DB-backed daily budget enforcement, and live `safe_mode` / `club_only` cutoffs.
  - `views.py`, `templates/`, `static/` — Mobile-first dark PWA UI with HTMX partial swaps, KaTeX math rendering, and vanilla JS guest fallback + explicit local progress import preview.
- **`club_admin/`**
  - `services.py` — Authoritative RBAC business logic for user management (enforcing Lead vs. Superadmin boundaries and self-lockout protection), live `SiteControl` updates, and DB size / quota health snapshots.
  - `views.py`, `forms.py`, `templates/` — Dedicated `/club/` UI for Overview, Club Packs (`/club/packs/`, `/club/packs/new`), paginated User Management (`/club/users/`), and Superadmin System Controls (`/club/system/`).

### Database Efficiency Design
- **Zero session or admin-log tables:** Uses `django.contrib.sessions.backends.signed_cookies` and `CookieStorage` flash messages (omitting `django.contrib.sessions` and `django.contrib.admin` from `INSTALLED_APPS`), avoiding `django_session` and `django_admin_log` completely.
- **Compact 1:1 user & progress tables:** No separate `UserProfile` or `UserPackProgress` tables, capped `seen_source_ids` (500 ints/user), and ~120 bytes per `UserPuzzleProgress` row.
