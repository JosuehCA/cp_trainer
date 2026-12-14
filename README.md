# CP Trainer

A phone-first, AI-backed competitive programming puzzle trainer built with **Django + HTMX + Google Gemini (`google-genai`)**. It turns real Codeforces and AtCoder problems into focused **1–3 minute** C++ snippet puzzles with a single `// TODO - CODE HERE` step and Socratic coaching (up to 3 turns).

- **Rated vs. Practice mode:** Rated mode auto-matches random-topic puzzles near your local Elo (starts at `800`) to prevent rating farming; Practice mode lets you drill any difficulty band, custom range, or any of the 36 official Codeforces topics.
- **Blind mode:** Hide platform & rating badges before starting so difficulty never biases your thinking.
- **Zero-login playing & sharing:** Open `/p/<id>` for a direct puzzle or `/pack/<code>` for a club mini-pack. Only creating club packs (`/packs/new`) is gated by a shared officer passphrase (`PACK_ADMIN_PASSPHRASE`).
- **$0/month cloud ready:** SQLite locally, **Supabase Free Tier PostgreSQL** in production.

---

## 1. Local Quickstart (SQLite)

Requires Python 3.12+.

```bash
# 1. Create virtualenv and install dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"

# 2. Configure environment
cp .env.example .env
# Edit .env and set GEMINI_API_KEY (from https://aistudio.google.com/apikey)

# 3. Migrate, seed the 20 bundled CF/AtCoder starter problems, and run
python manage.py migrate
python manage.py seed_starter
python manage.py runserver
```

Open `http://127.0.0.1:8000` on your laptop (or phone over local Wi-Fi via `python manage.py runserver 0.0.0.0:8000`).

### Running Tests (100% offline, zero Gemini calls)

```bash
pytest -v
```

---

## 2. Expanding the Problem Bank (`ingest` & `import_tags`)

The starter seed ships 20 real attributed Codeforces & AtCoder problems so you can play immediately. To pull hundreds or thousands more real problems:

```bash
# Pull Codeforces problems with editorials (open-r1/codeforces, CC-BY-4.0)
python manage.py ingest --source codeforces --limit 500

# Pull AtCoder problems with English statements + verified C++ AC solutions
# (deepmind/code_contests joined with Kenkoooo difficulty models)
python manage.py ingest --source atcoder --limit 500

# Or pull both at once:
python manage.py ingest --source all --limit 500
```

You can also ingest local JSONL dumps (`--cf-file path.jsonl` / `--atcoder-file path.jsonl`) or merge offline-curated AtCoder tags (`external_id -> list[str]`):

```bash
python manage.py import_tags my_atcoder_tags.json
```

---

## 3. Deploying for \$0/Month (Supabase + Render)

### Step A: Create a free PostgreSQL database on Supabase
1. Go to [supabase.com](https://supabase.com) and create a free account + **New Project** (pick the region closest to you, and save your database password).
2. Inside your Supabase project, click **Connect** (top bar) → **Connection String** → choose **Transaction pooler** (port `6543`, IPv4-compatible—important because free web hosts like Render connect over IPv4).
3. Copy the URI and replace `[YOUR-PASSWORD]` with your database password. It looks like:
   ```text
   postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres?sslmode=require
   ```
   *(Django is already configured with `DISABLE_SERVER_SIDE_CURSORS = True` so Supabase's Transaction Pooler works smoothly.)*

### Step B: Deploy the Django web app on Render Free Tier
1. Push this repo to GitHub.
2. In [render.com](https://render.com), click **New → Blueprint** (or **Web Service**) and connect your GitHub repo (`render.yaml` is already included).
3. Set these Environment Variables in Render:
   - `DATABASE_URL`: your Supabase Transaction Pooler URI from Step A
   - `GEMINI_API_KEY`: your Gemini Developer API key from Google AI Studio
   - `PACK_ADMIN_PASSPHRASE`: a shared passphrase for your ~5 club leads
   - `ALLOWED_HOSTS`: `<your-service>.onrender.com`
   - `CSRF_TRUSTED_ORIGINS`: `https://<your-service>.onrender.com`
4. Deploy! On startup, Render automatically runs `migrate` and `seed_starter`, then starts Gunicorn + WhiteNoise over HTTPS (required for iOS/Android **"Add to Home Screen"** PWA install).

> **Free-tier heads-up:** Render's free web tier sleeps after ~15 minutes of inactivity, so the very first visit takes ~30 seconds to wake up. All your problems, cached puzzles, club packs, and daily quota counts stay permanently safe in Supabase. Before a club meeting, have an officer open the pack link once to warm up the server.

---

## Architecture Overview

- `trainer/models.py` & `trainer/problem_bank.py` — Django ORM tables, AtCoder→CF difficulty normalization, eligibility filters, and uniform random selection.
- `trainer/ingestion.py` — Deterministic parsers & idempotent upserts for `open-r1/codeforces` and `deepmind/code_contests` + Kenkoooo.
- `trainer/ai/` — `LLMProvider` abstraction, Pydantic output schemas (`// TODO - CODE HERE` validation), Socratic & grounded prompts, and `GeminiProvider` (`google-genai` Interactions API with `gemini-3.8-flash` → `gemini-3.5-flash-lite` 429 failover).
- `trainer/services.py` — Game rules: memoized random draws, AtCoder topic backfill, 3-attempt coaching loop, strict solution non-leakage gating, hints/reveal (0 AI calls), and immutable club packs.
- `trainer/throttling.py` — NAT-safe layered throttling (~40 concurrent students on one school Wi-Fi IP), DB-backed `DailyAIUsage` budget cap, and constant-time passphrase verification.
- `trainer/views.py`, `templates/`, `static/` — Thin HTMX views + mobile-first dark PWA UI (`localStorage` solo Elo/streak/history and `/p/<id>` returning-visitor restore).
