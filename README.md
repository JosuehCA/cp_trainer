# CP Trainer

A phone-first, AI-backed competitive programming puzzle trainer built with **Django + HTMX + OpenAI (`openai` Responses API, `gpt-5.6-terra`)**. It turns real Codeforces and AtCoder problems into focused **1–3 minute** pure problem-solving drills—opening any puzzle instantaneously from the DB with **0 AI calls** and evaluating your algorithmic idea in plain English, pseudocode, or math shorthand with Socratic coaching (up to 3 turns).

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
# Edit .env and set OPENAI_API_KEY (default model: gpt-5.6-terra; optional OPENAI_BASE_URL)

# 3. Migrate, seed the 20 bundled CF/AtCoder starter problems, and run
python manage.py migrate
python manage.py seed_starter
python manage.py runserver
```

Open `http://127.0.0.1:8000` on your laptop (or phone over local Wi-Fi via `python manage.py runserver 0.0.0.0:8000`).

### Running Tests (100% offline, zero OpenAI calls)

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

# Backfill real Codeforces/AtCoder sample & problem diagrams (MIT-licensed likaixin/MMCode via HTTP Range requests)
python manage.py ingest --source images

# Or pull everything at once:
python manage.py ingest --source all --limit 500
```

You can also ingest local JSONL dumps (`--cf-file path.jsonl` / `--atcoder-file path.jsonl`) or merge offline-curated AtCoder tags (`external_id -> list[str]`):

```bash
python manage.py import_tags my_atcoder_tags.json
```

---

## 3. Deploying for \$0/Month (Supabase + Google Cloud Run)

### Step A: Create a free PostgreSQL database on Supabase
1. Go to [supabase.com](https://supabase.com) and create a free account + **New Project** (pick a US region like `us-central1` / `us-east-1` close to your Cloud Run region, and save your database password).
2. Inside your Supabase project, click **Connect** (top bar) → **Connection String** → choose **Transaction pooler** (port `6543`, IPv4-compatible).
3. Copy the URI and replace `[YOUR-PASSWORD]` with your database password:
   ```text
   postgresql://postgres.<project-ref>:<password>@aws-0-<region>.pooler.supabase.com:6543/postgres?sslmode=require
   ```
   *(Django is already configured with `DISABLE_SERVER_SIDE_CURSORS = True` so Supabase's Transaction Pooler works smoothly.)*
4. **Prevent Supabase's 7-day free-tier pause:** Once deployed, point any free external cron monitor (e.g., [cron-job.org](https://cron-job.org)) at `GET https://<your-service-url>/health/` once every 2–3 days. That endpoint runs `SELECT 1` against Supabase.

### Step B: Deploy on Google Cloud Run (Always Free tier)
The included `Dockerfile` packages Gunicorn + WhiteNoise listening on `$PORT` and works directly with Cloud Run's Always Free tier (`us-central1` / `us-east1` / `us-west1`):

```bash
gcloud run deploy cp-trainer \
  --source . \
  --region us-central1 \
  --allow-unauthenticated \
  --min-instances 0 \
  --max-instances 1 \
  --concurrency 80 \
  --set-env-vars "DEBUG=false,OPENAI_MODEL=gpt-5.6-terra,OPENAI_REASONING_EFFORT_LAZY=low,OPENAI_REASONING_EFFORT_COACH=medium,DAILY_AI_BUDGET=900"
```

Then set your secrets (`SECRET_KEY`, `DATABASE_URL`, `OPENAI_API_KEY`, `PACK_ADMIN_PASSPHRASE`, `ALLOWED_HOSTS`, `CSRF_TRUSTED_ORIGINS`, plus optional `OPENAI_BASE_URL`) via Cloud Run environment variables / Secret Manager (or automate deployments on push via GitHub Actions with an Artifact Registry cleanup policy to stay within the 0.5 GB Always Free storage limit).

- `--max-instances 1 --concurrency 80` keeps all ~40 concurrent club students sharing one container so the in-process AI concurrency semaphore and NAT-safe rate limiter work without Redis.
- `--min-instances 0` scales to zero when idle (~2–5s wake-up on the first visit).

*(Alternative: `render.yaml` is also included if you prefer one-click Render Free Web Service hosting.)*

---

## Architecture Overview

- `trainer/models.py` & `trainer/problem_bank.py` — Django ORM tables, AtCoder→CF difficulty normalization, eligibility filters, and uniform random selection.
- `trainer/ingestion.py` — Deterministic parsers & idempotent upserts for `open-r1/codeforces` and `deepmind/code_contests` + Kenkoooo.
- `trainer/ai/` — `LLMProvider` abstraction, strict Pydantic output schemas (`HintsSchema`, `TakeawaySchema`, `CoachReplySchema`, `CoachReplyWithTakeawaySchema`), Socratic & grounded prompts, and `OpenAIProvider` (`openai` Responses API running `gpt-5.6-terra` with per-task reasoning effort and `INFO` token usage logging).
- `trainer/services.py` — Game rules: 0-AI-call memoized random draws and club pack preview/swap, single-call lazy coaching & takeaway caching, lazy hint/reveal caching with AtCoder topic backfill, strict solution non-leakage gating, and immutable club packs.
- `trainer/throttling.py` — NAT-safe layered throttling (~40 concurrent students on one school Wi-Fi IP), DB-backed `DailyAIUsage` budget cap, and constant-time passphrase verification.
- `trainer/views.py`, `templates/`, `static/` — Thin HTMX views + mobile-first dark PWA UI (`localStorage` solo Elo/history and `/p/<id>` returning-visitor restore).
