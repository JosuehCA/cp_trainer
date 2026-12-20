from __future__ import annotations

import psycopg_pool
from django.db import connection
from django.db.backends.postgresql.base import DatabaseWrapper as PostgresDatabaseWrapper
from django.db.utils import ConnectionHandler
from django.test.utils import CaptureQueriesContext

from accounts.models import SiteControl
from club_admin.services import get_system_health_snapshot
from config.settings import _build_database_config
from trainer.ai.provider import FakeLLMProvider
from trainer.ai.schemas import CoachReplySchema
from trainer.models import DailyAIUsage, Pack, Puzzle
from trainer.services import publish_pack


def test_postgres_database_config_enables_psycopg_pool_health_checks_and_supavisor_cursors(
    monkeypatch,
):
    monkeypatch.delenv("DB_POOL_MAX_SIZE", raising=False)
    monkeypatch.delenv("DB_POOL_MAX_IDLE", raising=False)
    monkeypatch.delenv("DB_POOL_MAX_LIFETIME", raising=False)

    cfg = _build_database_config(
        "postgresql://user:pass@aws-0-us-east-1.pooler.supabase.com:6543/postgres",
        debug=False,
    )

    assert cfg["ENGINE"] == "django.db.backends.postgresql"
    assert cfg["CONN_MAX_AGE"] == 0
    assert cfg["CONN_HEALTH_CHECKS"] is True
    assert cfg["DISABLE_SERVER_SIDE_CURSORS"] is True
    assert cfg["OPTIONS"]["sslmode"] == "require"
    assert cfg["OPTIONS"]["pool"] == {
        "min_size": 0,
        "max_size": 6,
        "max_idle": 60,
        "max_lifetime": 300,
        "timeout": 10,
    }

    # Ensure Django 5.2's real ConnectionHandler + PostgreSQL backend constructs a
    # ConnectionPool from this config (does not open sockets because Django passes open=False).
    configured = ConnectionHandler({"default": cfg}).settings["default"]
    wrapper = PostgresDatabaseWrapper(configured, alias="test_pool_check")
    try:
        pool = wrapper.pool
        assert isinstance(pool, psycopg_pool.ConnectionPool)
        assert pool.min_size == 0
        assert pool.max_size == 6
        assert pool.max_idle == 60
        assert pool.max_lifetime == 300
    finally:
        PostgresDatabaseWrapper._connection_pools.pop("test_pool_check", None)


def test_postgres_database_config_honors_pool_env_overrides_and_clamps_minimums(monkeypatch):
    monkeypatch.setenv("DB_POOL_MAX_SIZE", "4")
    monkeypatch.setenv("DB_POOL_MAX_IDLE", "45")
    monkeypatch.setenv("DB_POOL_MAX_LIFETIME", "180")

    cfg = _build_database_config(
        "postgresql://user:pass@aws-0-us-east-1.pooler.supabase.com:6543/postgres",
        debug=True,
    )
    assert cfg["OPTIONS"]["pool"]["max_size"] == 4
    assert cfg["OPTIONS"]["pool"]["max_idle"] == 45
    assert cfg["OPTIONS"]["pool"]["max_lifetime"] == 180
    assert "sslmode" not in cfg["OPTIONS"]


def test_sqlite_fallback_config_has_no_postgres_pool_option():
    cfg = _build_database_config("", debug=True)
    assert cfg["ENGINE"] == "django.db.backends.sqlite3"
    assert "OPTIONS" not in cfg or "pool" not in cfg["OPTIONS"]


def test_club_dashboard_query_budget_and_skips_unused_system_metrics(
    client, db, trainee_user, approved_trainee_user, club_admin_user, superadmin_user, make_source_problem
):
    SiteControl.get_solo()
    s1 = make_source_problem(external_id="cf:1500P1")
    s2 = make_source_problem(external_id="cf:1500P2")
    p1 = Puzzle.objects.create(source_problem=s1, prompt_version="v4", brief=s1.title)
    p2 = Puzzle.objects.create(source_problem=s2, prompt_version="v4", brief=s2.title)
    publish_pack("Perf Pack", [p1.id, p2.id], created_by=club_admin_user)

    # Non-superadmin Club Lead: auth + SiteControl + 1 trainee aggregate + pack count + recent packs <= 5
    client.force_login(club_admin_user)
    with CaptureQueriesContext(connection) as lead_queries:
        lead_resp = client.get("/club/")
    assert lead_resp.status_code == 200
    assert len(lead_queries) <= 5
    lead_sql = "\n".join(q["sql"] for q in lead_queries)
    assert "trainer_dailyaiusage" not in lead_sql
    assert "trainer_sourceproblem" not in lead_sql
    assert "trainer_userpuzzleprogress" not in lead_sql
    assert "pg_database_size" not in lead_sql
    lead_html = lead_resp.content.decode("utf-8")
    assert "Perf Pack" in lead_html

    # Superadmin: same + DailyAIUsage <= 6
    client.force_login(superadmin_user)
    with CaptureQueriesContext(connection) as super_queries:
        super_resp = client.get("/club/")
    assert super_resp.status_code == 200
    assert len(super_queries) <= 6
    super_sql = "\n".join(q["sql"] for q in super_queries)
    assert "trainer_sourceproblem" not in super_sql
    assert "trainer_userpuzzleprogress" not in super_sql
    assert "pg_database_size" not in super_sql
    assert "Today's AI Calls" in super_resp.content.decode("utf-8")


def test_club_system_control_query_budget_and_accurate_counts(
    client, db, trainee_user, approved_trainee_user, club_admin_user, superadmin_user, make_user
):
    SiteControl.get_solo()
    make_user(username="inactive_perf", is_active=False, is_approved_by_club=False)
    DailyAIUsage.objects.create(date="2026-12-20", generation_calls=2, coaching_calls=3)

    client.force_login(superadmin_user)
    with CaptureQueriesContext(connection) as ctx:
        resp = client.get("/club/system/")
    assert resp.status_code == 200
    # auth + SiteControl (once!) + DailyAIUsage + 1 User aggregate + 1 combined table counts = 5
    assert len(ctx) <= 5
    site_control_queries = [q for q in ctx if "accounts_sitecontrol" in q["sql"]]
    assert len(site_control_queries) == 1

    snap = get_system_health_snapshot()
    assert snap["superadmin_count"] == 1
    assert snap["admin_count"] == 1
    assert snap["approved_trainees"] == 1
    assert snap["unapproved_trainees"] == 2
    assert snap["inactive_users"] == 1
    assert snap["total_users"] == 5


def test_club_users_list_defers_seen_source_ids_and_password_columns(
    client, db, club_admin_user, trainee_user
):
    trainee_user.seen_source_ids = [1, 2, 3, 4, 5]
    trainee_user.save(update_fields=["seen_source_ids"])

    client.force_login(club_admin_user)
    with CaptureQueriesContext(connection) as ctx:
        resp = client.get("/club/users/")
    assert resp.status_code == 200
    assert f"@{trainee_user.username}" in resp.content.decode("utf-8")

    # Find the paginated SELECT on accounts_user (not the auth lookup by id and not COUNT(*))
    list_queries = [
        q["sql"]
        for q in ctx
        if "FROM \"accounts_user\"" in q["sql"]
        and "COUNT(*)" not in q["sql"]
        and "ORDER BY" in q["sql"]
    ]
    assert len(list_queries) == 1
    assert "seen_source_ids" not in list_queries[0]
    assert '"password"' not in list_queries[0]


def test_rated_puzzle_draw_skips_topics_column_and_source_rejoin_on_cache_hit(
    client, db, trainee_user, make_source_problem
):
    src = make_source_problem(
        external_id="cf:850PERF",
        raw_difficulty=850,
        normalized_difficulty=850,
        topics=["greedy", "math"],
    )
    # Pre-warm memoized Puzzle row so we verify the cache-hit path cleanly
    Puzzle.objects.create(source_problem=src, prompt_version="v4", brief=src.title)

    client.force_login(trainee_user)
    with CaptureQueriesContext(connection) as ctx:
        resp = client.post("/api/puzzles/next", {"mode": "rated", "platform": "both"})
    assert resp.status_code == 200

    # Candidate ID query in Rated mode must NOT pull the topics JSON column
    candidate_queries = [
        q["sql"]
        for q in ctx
        if 'FROM "trainer_sourceproblem"' in q["sql"] and "EXISTS" in q["sql"]
    ]
    assert len(candidate_queries) == 1
    assert '"topics"' not in candidate_queries[0]

    # Memoized Puzzle lookup must NOT re-JOIN trainer_sourceproblem
    puzzle_lookup_queries = [
        q["sql"]
        for q in ctx
        if 'FROM "trainer_puzzle"' in q["sql"] and "ORDER BY" in q["sql"]
    ]
    assert len(puzzle_lookup_queries) == 1
    assert "JOIN" not in puzzle_lookup_queries[0]


def test_api_me_history_skips_redundant_user_refresh_query(client, db, trainee_user):
    client.force_login(trainee_user)
    with CaptureQueriesContext(connection) as ctx:
        resp = client.get("/api/me/history")
    assert resp.status_code == 200
    # Exactly 2 queries: AuthenticationMiddleware user lookup + UserPuzzleProgress list
    assert len(ctx) == 2
    user_queries = [q for q in ctx if 'FROM "accounts_user"' in q["sql"]]
    assert len(user_queries) == 1


def test_cached_hint_and_reveal_and_submit_eliminate_duplicate_db_round_trips(
    client, db, trainee_user, make_source_problem, monkeypatch
):
    SiteControl.get_solo()
    src = make_source_problem(external_id="cf:1200PERF", raw_difficulty=1200, normalized_difficulty=1200)
    puzzle = Puzzle.objects.create(
        source_problem=src,
        prompt_version="v4",
        brief=src.title,
        hints=["Hint one", "Hint two"],
        takeaway="Cached greedy takeaway.",
        topics=["greedy"],
    )

    client.force_login(trainee_user)

    # Cached Hint: single Puzzle lookup (no duplicate Puzzle query, no SourceProblem JOIN,
    # and lazy request.user isn't even queried on a cache hit!)
    with CaptureQueriesContext(connection) as hint_ctx:
        hint_resp = client.post(f"/api/puzzles/{puzzle.id}/hint", {"hint_index": "1"})
    assert hint_resp.status_code == 200
    assert "Hint one" in hint_resp.content.decode("utf-8")
    assert len(hint_ctx) == 1
    assert "JOIN" not in hint_ctx[0]["sql"]

    # Cached Reveal: single Puzzle JOIN SourceProblem lookup (not double-fetched in view + service + progress!)
    with CaptureQueriesContext(connection) as reveal_ctx:
        reveal_resp = client.post(
            f"/api/puzzles/{puzzle.id}/reveal",
            {"blind_mode": "0", "is_rated": "0", "hints_used": "1"},
        )
    assert reveal_resp.status_code == 200
    assert "Cached greedy takeaway." in reveal_resp.content.decode("utf-8")
    puzzle_selects = [q for q in reveal_ctx if 'FROM "trainer_puzzle"' in q["sql"]]
    assert len(puzzle_selects) == 1

    # Submit attempt: SiteControl queried once (not duplicated by submit_attempt!)
    provider = FakeLLMProvider(
        coach_factory=lambda _: CoachReplySchema(
            status="partial", feedback="Check edge case N=1.", missed_aspect="edge_case"
        )
    )
    monkeypatch.setattr("trainer.views.get_default_provider", lambda: provider)
    with CaptureQueriesContext(connection) as submit_ctx:
        submit_resp = client.post(
            f"/api/puzzles/{puzzle.id}/attempt",
            {
                "answer": "Sort and greedily pick smallest.",
                "attempt_number": "1",
                "history": "[]",
                "blind_mode": "0",
                "is_rated": "0",
                "hints_used": "0",
            },
        )
    assert submit_resp.status_code == 200
    site_control_queries = [q for q in submit_ctx if "accounts_sitecontrol" in q["sql"]]
    assert len(site_control_queries) == 1
