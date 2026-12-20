from __future__ import annotations

import json
import re

import pytest
from django.conf import settings as django_settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.db import connection

from accounts.models import SiteControl
from trainer.ai.provider import FakeLLMProvider
from trainer.ai.schemas import CoachReplySchema
from trainer.models import Puzzle, UserPuzzleProgress
from trainer.progress_services import compute_elo_delta
from trainer.services import publish_pack

User = get_user_model()


class _ExplodingProvider:
    def generate_structured(self, *args, **kwargs):
        raise AssertionError("No AI call should be made!")


@pytest.fixture
def override_provider(monkeypatch):
    def _set(provider):
        monkeypatch.setattr("trainer.views.get_default_provider", lambda: provider)
        return provider

    return _set


def test_custom_user_role_invariants_and_update_fields_save(db, make_user):
    trainee = make_user(username="promo_target", is_staff=False, is_approved_by_club=False)
    assert trainee.role_label == "Trainee"
    assert trainee.is_club_admin is False
    assert trainee.has_club_access is False

    # Promoting to superuser via update_fields must STILL persist is_staff & is_approved_by_club
    trainee.is_superuser = True
    trainee.save(update_fields=["is_superuser"])
    trainee.refresh_from_db()
    assert trainee.is_staff is True
    assert trainee.is_approved_by_club is True
    assert trainee.role_label == "Superadmin"
    assert trainee.is_club_admin is True
    assert trainee.has_club_access is True


def test_signed_cookie_sessions_and_zero_session_or_admin_log_tables(db):
    assert django_settings.SESSION_ENGINE == "django.contrib.sessions.backends.signed_cookies"
    assert django_settings.MESSAGE_STORAGE == "django.contrib.messages.storage.cookie.CookieStorage"
    assert not hasattr(django_settings, "PACK_ADMIN_PASSPHRASE")

    tables = set(connection.introspection.table_names())
    assert "django_session" not in tables
    assert "django_admin_log" not in tables
    assert "accounts_user" in tables
    assert "accounts_sitecontrol" in tables
    assert "trainer_userpuzzleprogress" in tables


def test_ensure_superadmin_command_idempotent_and_noop_when_unset(db, monkeypatch):
    monkeypatch.delenv("BOOTSTRAP_SUPERADMIN_USERNAME", raising=False)
    monkeypatch.delenv("BOOTSTRAP_SUPERADMIN_PASSWORD", raising=False)
    call_command("ensure_superadmin")
    assert User.objects.count() == 0

    monkeypatch.setenv("BOOTSTRAP_SUPERADMIN_USERNAME", "root_owner")
    monkeypatch.setenv("BOOTSTRAP_SUPERADMIN_PASSWORD", "OwnerPass!2026")
    monkeypatch.setenv("BOOTSTRAP_SUPERADMIN_EMAIL", "owner@club.edu")
    call_command("ensure_superadmin")

    owner = User.objects.get(username="root_owner")
    assert owner.is_superuser is True
    assert owner.is_staff is True
    assert owner.is_approved_by_club is True
    orig_hash = owner.password

    # Second run is a clean no-op and never overwrites password
    monkeypatch.setenv("BOOTSTRAP_SUPERADMIN_PASSWORD", "DifferentPass!2026")
    call_command("ensure_superadmin")
    owner.refresh_from_db()
    assert owner.password == orig_hash


def test_public_signup_creates_unapproved_trainee_and_respects_signup_toggle(client, db):
    # Open signup creates unapproved trainee and logs them in
    resp = client.post(
        "/accounts/signup/",
        {
            "username": "new_coder",
            "first_name": "Alex",
            "email": "alex@school.edu",
            "password1": "SafePass!2026",
            "password2": "SafePass!2026",
        },
    )
    assert resp.status_code == 302
    assert resp["Location"] == "/"

    user = User.objects.get(username="new_coder")
    assert user.is_staff is False
    assert user.is_superuser is False
    assert user.is_approved_by_club is False
    assert user.elo_rating == 800

    # Authenticated user visiting signup redirects home
    assert client.get("/accounts/signup/").status_code == 302

    # Pause public signup -> GET shows paused notice, POST returns 403 and creates zero users
    client.logout()
    control = SiteControl.get_solo()
    control.allow_public_signup = False
    control.save()

    closed_get = client.get("/accounts/signup/")
    assert closed_get.status_code == 200
    assert "paused" in closed_get.content.decode("utf-8").lower()

    closed_post = client.post(
        "/accounts/signup/",
        {
            "username": "blocked_bot",
            "password1": "SafePass!2026",
            "password2": "SafePass!2026",
        },
    )
    assert closed_post.status_code == 403
    assert not User.objects.filter(username="blocked_bot").exists()


def test_login_safe_next_logout_post_only_and_settings_actions(client, db, make_user):
    user = make_user(username="alice", password="InitialPass!2026", elo_rating=1240, seen_source_ids=[1, 2])

    # Rejects open redirect on external ?next=
    login_resp = client.post(
        "/accounts/login/",
        {
            "username": "alice",
            "password": "InitialPass!2026",
            "next": "https://evil.example/phish",
        },
    )
    assert login_resp.status_code == 302
    assert login_resp["Location"] == "/"

    # Settings page must not autofocus the Current Password input
    settings_html = client.get("/accounts/settings/").content.decode("utf-8")
    assert "autofocus" not in settings_html

    # Profile update
    prof = client.post(
        "/accounts/settings/",
        {"action": "update_profile", "first_name": "Alice Chen", "email": "alice@club.edu"},
    )
    assert prof.status_code == 302
    user.refresh_from_db()
    assert user.first_name == "Alice Chen"
    assert user.email == "alice@club.edu"

    # Password change keeps session alive via update_session_auth_hash
    pw = client.post(
        "/accounts/settings/",
        {
            "action": "change_password",
            "old_password": "InitialPass!2026",
            "new_password1": "UpdatedPass!2026",
            "new_password2": "UpdatedPass!2026",
        },
    )
    assert pw.status_code == 302
    assert client.get("/accounts/settings/").status_code == 200

    # Reset rating & clear seen
    assert client.post("/accounts/settings/", {"action": "reset_rating"}).status_code == 302
    assert client.post("/accounts/settings/", {"action": "clear_seen"}).status_code == 302
    user.refresh_from_db()
    assert user.elo_rating == 800
    assert user.seen_source_ids == []

    # Logout rejects GET (405) and succeeds on POST
    assert client.get("/accounts/logout/").status_code == 405
    assert client.post("/accounts/logout/").status_code == 302
    assert client.get("/accounts/settings/").status_code == 302


def test_nav_visibility_by_role(client, db, trainee_user, club_admin_user, superadmin_user):
    guest_html = client.get("/").content.decode("utf-8")
    assert "Log in" in guest_html
    assert "Club Admin" not in guest_html

    client.force_login(trainee_user)
    trainee_html = client.get("/").content.decode("utf-8")
    assert "@trainee_public" in trainee_html
    assert "Club Admin" not in trainee_html

    for admin in (club_admin_user, superadmin_user):
        client.force_login(admin)
        admin_html = client.get("/").content.decode("utf-8")
        assert "Club Admin" in admin_html
        assert "/club/" in admin_html


def test_authenticated_rated_solve_replay_idempotency_and_clamped_floor_refund(
    client, db, make_user, make_source_problem, override_provider
):
    user = make_user(username="rated_player", elo_rating=805)
    p1_src = make_source_problem(external_id="cf:850A", raw_difficulty=850, normalized_difficulty=850)
    p2_src = make_source_problem(external_id="cf:860B", raw_difficulty=860, normalized_difficulty=860)

    override_provider(
        FakeLLMProvider(
            coach_factory=lambda _: CoachReplySchema(
                status="solved",
                feedback="Clean O(N) solution!",
                missed_aspect="none",
                takeaway="Greedy sorting works in O(N log N).",
                topics=["greedy"],
            )
        )
    )

    client.force_login(user)

    # 1. Draw rated puzzle: server ignores spoofed player_rating=2400 and records seen_source_ids
    draw = client.post(
        "/api/puzzles/next",
        {"mode": "rated", "platform": "both", "player_rating": "2400", "exclude_source_ids": "[]"},
    )
    assert draw.status_code == 200
    pid1 = re.search(r'data-puzzle-id="([a-z0-9]{8})"', draw.content.decode()).group(1)
    user.refresh_from_db()
    assert len(user.seen_source_ids) == 1
    first_src = Puzzle.objects.select_related("source_problem").get(pk=pid1).source_problem

    # 2. Solve with 1 hint used -> server applies exact formula + OOB nav rating update
    expected_delta = compute_elo_delta(805, first_src.normalized_difficulty, "solved", 1, 1)
    expected_rating = max(800, 805 + expected_delta)
    solve = client.post(
        f"/api/puzzles/{pid1}/attempt",
        {
            "attempt_number": "1",
            "answer": "Sort and greedily match.",
            "history": "[]",
            "is_rated": "1",
            "hints_used": "1",
        },
    )
    assert solve.status_code == 200
    solve_html = solve.content.decode("utf-8")
    assert f'<strong id="nav-rating-val" hx-swap-oob="outerHTML">{expected_rating}</strong>' in solve_html
    user.refresh_from_db()
    assert user.elo_rating == expected_rating
    assert user.total_solved == 1
    prog1 = UserPuzzleProgress.objects.get(user=user, puzzle_id=pid1)
    assert prog1.hints_used == 1
    assert prog1.elo_delta == expected_rating - 805

    # 3. Replaying same puzzle never double-scores Elo or total_solved
    replay = client.post(
        f"/api/puzzles/{pid1}/attempt",
        {
            "attempt_number": "1",
            "answer": "Sort and greedily match.",
            "history": "[]",
            "is_rated": "1",
            "hints_used": "0",
        },
    )
    assert replay.status_code == 200
    assert "Already recorded" in replay.content.decode("utf-8")
    assert 'id="nav-rating-val"' not in replay.content.decode("utf-8")
    user.refresh_from_db()
    assert user.elo_rating == expected_rating
    assert user.total_solved == 1

    # 4. Clamped floor loss (805 -> 800, clamped delta -5) + report refunds EXACTLY +5 (not raw -15!)
    user.elo_rating = 805
    user.save(update_fields=["elo_rating"])
    other_src = p2_src if first_src.id == p1_src.id else p1_src
    p2 = Puzzle.objects.create(
        source_problem=other_src,
        prompt_version="v4",
        brief=other_src.title,
        takeaway="Use DP.",
    )
    rev = client.post(f"/api/puzzles/{p2.id}/reveal", {"is_rated": "1", "hints_used": "0"})
    assert rev.status_code == 200
    user.refresh_from_db()
    assert user.elo_rating == 800
    prog2 = UserPuzzleProgress.objects.get(user=user, puzzle=p2)
    assert prog2.elo_delta == -5  # Clamped, NOT raw ~-14

    # First report refunds back to 805 (emits OOB #nav-rating-val)
    rep1 = client.post(f"/api/puzzles/{p2.id}/report", {"reason": "bad_statement"})
    assert rep1.status_code == 200
    assert '<strong id="nav-rating-val" hx-swap-oob="outerHTML">805</strong>' in rep1.content.decode()
    user.refresh_from_db()
    assert user.elo_rating == 805

    # Second report never refunds twice
    rep2 = client.post(f"/api/puzzles/{p2.id}/report", {"reason": "bad_statement"})
    assert rep2.status_code == 200
    user.refresh_from_db()
    assert user.elo_rating == 805


def test_authenticated_pack_runner_restore_auto_resume_and_fresh_replay(
    client, db, approved_trainee_user, club_admin_user, make_source_problem
):
    s1 = make_source_problem(external_id="cf:1100P1", raw_difficulty=1100, normalized_difficulty=1100)
    s2 = make_source_problem(external_id="cf:1200P2", raw_difficulty=1200, normalized_difficulty=1200)
    p1 = Puzzle.objects.create(
        source_problem=s1,
        prompt_version="v4",
        brief=s1.title,
        hints=["Think about sorting.", "Scan left to right."],
        takeaway="Sort and sweep.",
    )
    p2 = Puzzle.objects.create(
        source_problem=s2,
        prompt_version="v4",
        brief=s2.title,
        takeaway="Binary search on the answer.",
    )
    pack = publish_pack("Weekly Set", [p1.id, p2.id], created_by=club_admin_user)

    UserPuzzleProgress.objects.create(
        user=approved_trainee_user,
        puzzle=p1,
        outcome_kind=UserPuzzleProgress.Outcome.SOLVED,
        attempt_number=2,
        hints_used=1,
        is_rated=False,
        elo_delta=0,
    )

    client.force_login(approved_trainee_user)

    # Opening /pack/<code> without ?i= redirects to first incomplete slot (i=1)
    auto = client.get(f"/pack/{pack.code}")
    assert auto.status_code == 302
    assert auto["Location"] == f"/pack/{pack.code}?i=1"

    # Visiting completed slot ?i=0 restores outcome, cached hint, Next in Pack button, and i=0&fresh=1 link
    slot0 = client.get(f"/pack/{pack.code}?i=0")
    assert slot0.status_code == 200
    html0 = slot0.content.decode("utf-8")
    assert "Restored your synced progress." in html0
    assert "Solved in 2 attempts" in html0
    assert "Think about sorting." in html0
    assert "Sort and sweep." in html0
    assert f'data-pack-next-url="/pack/{pack.code}?i=1"' in html0
    assert f'href="/pack/{pack.code}?i=0&amp;fresh=1"' in html0

    # Visiting ?i=0&fresh=1 renders clean Turn 1 composer
    fresh0 = client.get(f"/pack/{pack.code}?i=0&fresh=1")
    assert fresh0.status_code == 200
    fresh_html = fresh0.content.decode("utf-8")
    assert "Turn 1 of 3" in fresh_html
    assert 'id="attempt-form"' in fresh_html

    # Shared puzzle /p/<id> restores synced progress, and ?blind=1&fresh=1 renders fresh
    shared = client.get(f"/p/{p1.id}?blind=1")
    assert shared.status_code == 200
    shared_html = shared.content.decode("utf-8")
    assert "Solved in 2 attempts" in shared_html
    assert f'href="/p/{p1.id}?blind=1&amp;fresh=1"' in shared_html


def test_api_me_auth_guards_and_import_local_clamping_and_validation(
    client, db, trainee_user, make_source_problem
):
    # Unauthenticated HTMX/JSON guards must NEVER return 302 login HTML
    unauth_hist = client.get("/api/me/history", HTTP_HX_REQUEST="true")
    assert unauth_hist.status_code == 403
    assert "Session expired" in unauth_hist.content.decode("utf-8")

    unauth_import = client.post(
        "/api/me/import-local",
        data=json.dumps({"rating": 1200}),
        content_type="application/json",
    )
    assert unauth_import.status_code == 401
    assert unauth_import.json()["ok"] is False

    # Prepare valid puzzle in DB
    s1 = make_source_problem(external_id="cf:1300IMP", raw_difficulty=1300, normalized_difficulty=1300)
    p1 = Puzzle.objects.create(source_problem=s1, prompt_version="v4", brief=s1.title, takeaway="DP")

    client.force_login(trainee_user)

    # Import raw localStorage payload with malicious/extreme/in-progress fields -> clamped safely!
    payload = {
        "rating": 99999,
        "totalSolved": 12,
        "seenSourceIds": list(range(1, 650)),
        "puzzleHistory": {
            p1.id: {
                "outcomeKind": "solved",
                "attemptNumber": 99,
                "hints": ["h1", "h2", "h3"],
                "isRated": True,
                "eloDelta": 5000,
                "reported": False,
            },
            "inprog99": {
                "outcomeKind": None,
                "attemptNumber": 1,
                "hints": [],
            },
            "ghost999": {
                "outcomeKind": "solved",
                "attemptNumber": 1,
                "hints": [],
            },
        },
    }
    imp = client.post(
        "/api/me/import-local",
        data=json.dumps(payload),
        content_type="application/json",
    )
    assert imp.status_code == 200
    data = imp.json()
    assert data["ok"] is True
    assert data["imported_puzzles"] == 1
    assert data["elo_rating"] == 3500  # Clamped max
    assert data["total_solved"] == 12

    trainee_user.refresh_from_db()
    assert trainee_user.elo_rating == 3500
    assert len(trainee_user.seen_source_ids) == 500
    prog = UserPuzzleProgress.objects.get(user=trainee_user, puzzle=p1)
    assert prog.attempt_number == 3  # Clamped
    assert prog.hints_used == 2  # Clamped
    assert prog.elo_delta == 100  # Clamped

    # History dialog, reset rating (OOB), and clear seen
    hist = client.get("/api/me/history")
    assert hist.status_code == 200
    assert p1.id in hist.content.decode("utf-8")

    reset = client.post("/api/me/reset-rating")
    assert reset.status_code == 200
    assert '<strong id="nav-rating-val" hx-swap-oob="outerHTML">800</strong>' in reset.content.decode()
    trainee_user.refresh_from_db()
    assert trainee_user.elo_rating == 800

    cleared = client.post("/api/me/clear-seen")
    assert cleared.status_code == 200
    trainee_user.refresh_from_db()
    assert trainee_user.seen_source_ids == []


def test_import_local_blocks_phantom_elo_refund_and_handles_infinity_overflow(
    client, db, make_user, make_source_problem
):
    user = make_user(username="existing_sync", elo_rating=1200, total_solved=3)
    src = make_source_problem(external_id="cf:1300PHANTOM", raw_difficulty=1300, normalized_difficulty=1300)
    puzzle = Puzzle.objects.create(source_problem=src, prompt_version="v4", brief=src.title, takeaway="Greedy")

    client.force_login(user)

    # Crafted import with negative eloDelta and Infinity numeric values
    crafted = json.dumps(
        {
            "rating": float("inf"),
            "totalSolved": 10,
            "seenSourceIds": [float("inf"), 42],
            "puzzleHistory": {
                puzzle.id: {
                    "outcomeKind": "failed",
                    "attemptNumber": 3,
                    "hints": [],
                    "isRated": True,
                    "eloDelta": -100,
                    "reported": False,
                }
            },
        }
    )
    resp = client.post("/api/me/import-local", data=crafted, content_type="application/json")
    assert resp.status_code == 200
    assert resp.json()["ok"] is True

    # Reporting the imported puzzle must NOT grant a phantom +100 Elo refund!
    rep = client.post(f"/api/puzzles/{puzzle.id}/report", {"reason": "bad_statement"})
    assert rep.status_code == 200
    user.refresh_from_db()
    assert user.elo_rating == 1200


def test_settings_profile_and_password_updates_do_not_clobber_concurrent_user_fields(
    client, db, make_user
):
    from django.contrib.auth import get_user_model

    UserModel = get_user_model()
    user = make_user(username="race_user", password="InitialPass!2026", elo_rating=900)
    client.force_login(user)

    # Verify update_profile and change_password use explicit update_fields and preserve concurrent changes
    called_update_fields: list[list[str] | None] = []
    orig_save = UserModel.save

    def spy_save(self, *args, **kwargs):
        called_update_fields.append(kwargs.get("update_fields"))
        return orig_save(self, *args, **kwargs)

    import unittest.mock as mock

    with mock.patch.object(UserModel, "save", spy_save):
        assert client.post(
            "/accounts/settings/",
            {"action": "update_profile", "first_name": "Race Name", "email": "race@club.edu"},
        ).status_code == 302
        assert client.post(
            "/accounts/settings/",
            {
                "action": "change_password",
                "old_password": "InitialPass!2026",
                "new_password1": "NewRacePass!2026",
                "new_password2": "NewRacePass!2026",
            },
        ).status_code == 302

    assert ["first_name", "email"] in called_update_fields
    assert ["password"] in called_update_fields


def test_htmx_before_swap_allows_404_error_banners():
    from pathlib import Path

    js = (
        Path(__file__).resolve().parent.parent
        / "trainer"
        / "static"
        / "trainer"
        / "js"
        / "app.js"
    ).read_text(encoding="utf-8")
    assert "status === 404" in js


def test_view_level_safe_mode_and_club_only_cutoffs_preserve_draft_and_allow_cached_zero_ai(
    client, db, trainee_user, approved_trainee_user, make_source_problem, override_provider
):
    src = make_source_problem(external_id="cf:1400CUT", raw_difficulty=1400, normalized_difficulty=1400)
    puzzle_cached = Puzzle.objects.create(
        source_problem=src,
        prompt_version="v4",
        brief=src.title,
        hints=["Cached hint 1", "Cached hint 2"],
        takeaway="Cached takeaway.",
    )
    src2 = make_source_problem(external_id="cf:1450CUT", raw_difficulty=1450, normalized_difficulty=1450)
    puzzle_uncached = Puzzle.objects.create(
        source_problem=src2,
        prompt_version="v4",
        brief=src2.title,
        hints=[],
        takeaway="",
    )

    override_provider(FakeLLMProvider())
    control = SiteControl.get_solo()

    # 1. Club Only cutoff: guest & public trainee get 403 (draft preserved), approved trainee gets 200
    control.ai_access_mode = SiteControl.AIAccessMode.CLUB_ONLY
    control.save()

    draft = "Keep this greedy argument intact"
    guest_attempt = client.post(
        f"/api/puzzles/{puzzle_uncached.id}/attempt",
        {"attempt_number": "1", "answer": draft, "history": "[]"},
    )
    assert guest_attempt.status_code == 403
    assert draft in guest_attempt.content.decode("utf-8")
    assert "approved club members" in guest_attempt.content.decode("utf-8").lower()

    client.force_login(trainee_user)
    pub_attempt = client.post(
        f"/api/puzzles/{puzzle_uncached.id}/attempt",
        {"attempt_number": "1", "answer": draft, "history": "[]"},
    )
    assert pub_attempt.status_code == 403
    assert draft in pub_attempt.content.decode("utf-8")

    # Cached hints, cached reveals, and 0-AI puzzle draw STILL work under club_only!
    override_provider(_ExplodingProvider())
    assert client.post("/api/puzzles/next", {"mode": "practice", "band": "all"}).status_code == 200
    assert client.post(f"/api/puzzles/{puzzle_cached.id}/hint", {"hint_index": "1"}).status_code == 200
    assert client.post(f"/api/puzzles/{puzzle_cached.id}/reveal", {"blind_mode": "0"}).status_code == 200

    # Approved trainee CAN run AI coaching under club_only
    override_provider(FakeLLMProvider())
    client.force_login(approved_trainee_user)
    ok_attempt = client.post(
        f"/api/puzzles/{puzzle_uncached.id}/attempt",
        {"attempt_number": "1", "answer": draft, "history": "[]"},
    )
    assert ok_attempt.status_code == 200

    # 2. Safe Mode: blocks even approved trainee with 503 + preserves draft, cached/draw still 200
    control.ai_access_mode = SiteControl.AIAccessMode.SAFE_MODE
    control.save()

    safe_attempt = client.post(
        f"/api/puzzles/{puzzle_uncached.id}/attempt",
        {"attempt_number": "1", "answer": draft, "history": "[]"},
    )
    assert safe_attempt.status_code == 503
    assert draft in safe_attempt.content.decode("utf-8")
    assert "safe mode" in safe_attempt.content.decode("utf-8").lower()

    assert client.post(f"/api/puzzles/{puzzle_uncached.id}/hint", {"hint_index": "1"}).status_code == 503
    assert client.post(f"/api/puzzles/{puzzle_uncached.id}/reveal", {"blind_mode": "0"}).status_code == 503

    override_provider(_ExplodingProvider())
    assert client.post("/api/puzzles/next", {"mode": "practice", "band": "all"}).status_code == 200
    assert client.post(f"/api/puzzles/{puzzle_cached.id}/hint", {"hint_index": "1"}).status_code == 200
    assert client.post(f"/api/puzzles/{puzzle_cached.id}/reveal", {"blind_mode": "0"}).status_code == 200
