from __future__ import annotations

from django.contrib.auth import get_user_model
from django.test import Client

from accounts.models import SiteControl
from club_admin.services import get_system_health_snapshot
from trainer.models import Pack, Puzzle
from trainer.services import publish_pack

User = get_user_model()


def test_club_admin_rbac_blocks_guests_and_trainees_everywhere(
    client, db, trainee_user, approved_trainee_user
):
    get_routes = ["/club/", "/club/packs/", "/club/packs/new", "/club/users/", "/club/system/"]
    post_routes = [
        "/club/api/packs/preview",
        "/club/api/packs/swap",
        "/club/api/packs",
        "/club/users/create",
        f"/club/users/{trainee_user.pk}/approval",
        f"/club/users/{trainee_user.pk}/active",
        f"/club/users/{trainee_user.pk}/reset-password",
        f"/club/users/{trainee_user.pk}/role",
        f"/club/users/{trainee_user.pk}/delete",
        "/club/system/",
    ]

    # Guest: GET -> 302 login redirect; POST & HTMX -> 403 (never 302)
    for route in get_routes:
        resp = client.get(route)
        assert resp.status_code == 302
        assert "/accounts/login/" in resp["Location"]

        htmx_resp = client.get(route, HTTP_HX_REQUEST="true")
        assert htmx_resp.status_code == 403
        assert htmx_resp["HX-Retarget"] == "#club-alerts"

    for route in post_routes:
        assert client.post(route, {}).status_code == 403

    # Approved trainee still has zero Club Admin access (403 on all GET & POST)
    client.force_login(approved_trainee_user)
    for route in get_routes:
        assert client.get(route).status_code == 403
    for route in post_routes:
        assert client.post(route, {}).status_code == 403


def test_club_lead_manages_trainees_and_packs_but_blocked_from_admin_and_system_controls(
    client, db, trainee_user, club_admin_user, superadmin_user, make_user, make_source_problem
):
    other_admin = make_user(username="second_lead", is_staff=True, is_approved_by_club=True)
    client.force_login(club_admin_user)

    # Dashboard, packs list, users list all accessible; System tab & AI calls card hidden for leads
    dash = client.get("/club/")
    assert dash.status_code == 200
    dash_html = dash.content.decode("utf-8")
    assert "/club/system/" not in dash_html
    assert "Today's AI Calls" not in dash_html

    # Lead creates a new approved trainee
    create_resp = client.post(
        "/club/users/create",
        {
            "username": "fresh_member",
            "first_name": "Sam",
            "email": "sam@school.edu",
            "password": "ClubMember!2026",
            "is_approved_by_club": "on",
        },
    )
    assert create_resp.status_code == 302
    created = User.objects.get(username="fresh_member")
    assert created.is_approved_by_club is True
    assert created.is_staff is False

    # Lead approves and unapproves a public trainee
    app_on = client.post(
        f"/club/users/{trainee_user.pk}/approval",
        {"value": "1"},
        HTTP_HX_REQUEST="true",
    )
    assert app_on.status_code == 200
    trainee_user.refresh_from_db()
    assert trainee_user.is_approved_by_club is True

    app_off = client.post(
        f"/club/users/{trainee_user.pk}/approval",
        {"value": "0"},
        HTTP_HX_REQUEST="true",
    )
    assert app_off.status_code == 200
    trainee_user.refresh_from_db()
    assert trainee_user.is_approved_by_club is False

    # Lead CANNOT create an Admin, modify another Admin, promote/demote, delete, or open /club/system/
    assert client.post(
        "/club/users/create",
        {
            "username": "rogue_admin",
            "password": "ClubMember!2026",
            "make_admin": "on",
        },
    ).status_code == 403
    assert not User.objects.filter(username="rogue_admin").exists()

    assert client.post(f"/club/users/{other_admin.pk}/approval", {"value": "0"}).status_code == 403
    assert client.post(f"/club/users/{other_admin.pk}/active", {"value": "0"}).status_code == 403
    assert client.post(
        f"/club/users/{other_admin.pk}/reset-password",
        {"new_password": "NewAdminPass!2026"},
    ).status_code == 403
    assert client.post(f"/club/users/{trainee_user.pk}/role", {"value": "1"}).status_code == 403
    assert client.post(f"/club/users/{trainee_user.pk}/delete").status_code == 403
    assert client.get("/club/system/").status_code == 403
    assert client.post("/club/system/", {"ai_access_mode": "safe_mode"}).status_code == 403

    # Lead publishes a pack and sees creator attribution on /club/packs/
    s1 = make_source_problem(external_id="cf:1500CL1")
    s2 = make_source_problem(external_id="cf:1500CL2")
    p1 = Puzzle.objects.create(source_problem=s1, prompt_version="v4", brief=s1.title)
    p2 = Puzzle.objects.create(source_problem=s2, prompt_version="v4", brief=s2.title)
    pub = client.post(
        "/club/api/packs",
        {"title": "Lead Pack", "puzzle_ids": [p1.id, p2.id]},
    )
    assert pub.status_code == 200
    pack = Pack.objects.get(title="Lead Pack")
    assert pack.created_by == club_admin_user

    packs_page = client.get("/club/packs/").content.decode("utf-8")
    assert "Lead Pack" in packs_page
    assert f"@{club_admin_user.username}" in packs_page


def test_deactivation_permanently_revokes_signed_cookie_even_after_reactivation(
    db, make_user, club_admin_user
):
    trainee = make_user(username="revoke_me", password="OldPassword!2026")

    trainee_client = Client()
    login_resp = trainee_client.post(
        "/accounts/login/",
        {"username": "revoke_me", "password": "OldPassword!2026"},
    )
    assert login_resp.status_code == 302
    assert trainee_client.get("/accounts/settings/").status_code == 200

    # Club Lead deactivates Trainee -> old signed cookie immediately rejected
    lead_client = Client()
    lead_client.force_login(club_admin_user)
    deact = lead_client.post(f"/club/users/{trainee.pk}/active", {"value": "0"})
    assert deact.status_code == 302
    assert trainee_client.get("/accounts/settings/").status_code == 302

    # Club Lead reactivates Trainee WITHOUT password change -> old signed cookie STILL rejected (session_epoch!)
    react = lead_client.post(f"/club/users/{trainee.pk}/active", {"value": "1"})
    assert react.status_code == 302
    assert trainee_client.get("/accounts/settings/").status_code == 302

    # Fresh login succeeds
    assert trainee_client.post(
        "/accounts/login/",
        {"username": "revoke_me", "password": "OldPassword!2026"},
    ).status_code == 302
    assert trainee_client.get("/accounts/settings/").status_code == 200

    # Password reset by Club Lead immediately revokes the fresh signed cookie
    pw_reset = lead_client.post(
        f"/club/users/{trainee.pk}/reset-password",
        {"new_password": "BrandNewPass!2026"},
    )
    assert pw_reset.status_code == 302
    assert trainee_client.get("/accounts/settings/").status_code == 302


def test_superadmin_admin_lifecycle_hard_delete_and_self_lockout_protection(
    client, db, trainee_user, club_admin_user, superadmin_user, make_user
):
    other_super = make_user(username="second_super", is_superuser=True)
    client.force_login(superadmin_user)

    # Create Admin directly -> automatically approved for club
    resp = client.post(
        "/club/users/create",
        {
            "username": "new_lead",
            "password": "LeadPass!2026",
            "is_approved_by_club": "",
            "make_admin": "on",
        },
    )
    assert resp.status_code == 302
    new_lead = User.objects.get(username="new_lead")
    assert new_lead.is_staff is True
    assert new_lead.is_superuser is False
    assert new_lead.is_approved_by_club is True

    # Promote public trainee -> Admin (also sets is_approved_by_club=True)
    prom = client.post(f"/club/users/{trainee_user.pk}/role", {"value": "1"})
    assert prom.status_code == 302
    trainee_user.refresh_from_db()
    assert trainee_user.is_staff is True
    assert trainee_user.is_approved_by_club is True

    # Demote back to Trainee
    dem = client.post(f"/club/users/{trainee_user.pk}/role", {"value": "0"})
    assert dem.status_code == 302
    trainee_user.refresh_from_db()
    assert trainee_user.is_staff is False

    # Reset Admin password & deactivate Admin
    assert client.post(
        f"/club/users/{new_lead.pk}/reset-password",
        {"new_password": "LeadPassReset!2026"},
    ).status_code == 302
    assert client.post(f"/club/users/{new_lead.pk}/active", {"value": "0"}).status_code == 302
    new_lead.refresh_from_db()
    assert new_lead.is_active is False

    # Hard-delete both Trainee and Admin
    assert client.post(f"/club/users/{new_lead.pk}/delete").status_code == 302
    assert not User.objects.filter(pk=new_lead.pk).exists()
    assert client.post(f"/club/users/{trainee_user.pk}/delete", HTTP_HX_REQUEST="true").status_code == 200
    assert not User.objects.filter(pk=trainee_user.pk).exists()

    # Self-lockout & other-superuser protection
    for protected in (superadmin_user, other_super):
        assert client.post(f"/club/users/{protected.pk}/active", {"value": "0"}).status_code == 403
        assert client.post(f"/club/users/{protected.pk}/role", {"value": "0"}).status_code == 403
        assert client.post(f"/club/users/{protected.pk}/delete").status_code == 403
        assert client.post(
            f"/club/users/{protected.pk}/reset-password",
            {"new_password": "AttemptedHijack!2026"},
        ).status_code == 403


def test_superadmin_system_controls_and_health_snapshot_partition(
    client, db, trainee_user, approved_trainee_user, club_admin_user, superadmin_user
):
    client.force_login(superadmin_user)

    super_dash = client.get("/club/")
    assert super_dash.status_code == 200
    assert "Today's AI Calls" in super_dash.content.decode("utf-8")

    get_sys = client.get("/club/system/")
    assert get_sys.status_code == 200
    body = get_sys.content.decode("utf-8")
    assert "Superadmin System Controls" in body
    assert "500 MB" in body or "in-memory DB" in body

    post_sys = client.post(
        "/club/system/",
        {
            "ai_access_mode": "club_only",
            "allow_public_signup": "",
            "daily_ai_budget_override": "250",
        },
    )
    assert post_sys.status_code == 302
    control = SiteControl.get_solo()
    assert control.ai_access_mode == SiteControl.AIAccessMode.CLUB_ONLY
    assert control.allow_public_signup is False
    assert control.daily_ai_budget_override == 250
    assert control.updated_by == superadmin_user

    snap = get_system_health_snapshot()
    assert snap["superadmin_count"] == 1
    assert snap["admin_count"] == 1
    assert snap["approved_trainees"] == 1
    assert snap["unapproved_trainees"] == 1
    assert (
        snap["superadmin_count"]
        + snap["admin_count"]
        + snap["approved_trainees"]
        + snap["unapproved_trainees"]
        == snap["total_users"]
    )
    assert snap["effective_daily_budget"] == 250


def test_club_users_search_filters_and_pagination(
    client, db, club_admin_user, trainee_user, approved_trainee_user, make_user
):
    inactive = make_user(username="sleeping_student", is_active=False)
    client.force_login(club_admin_user)

    def _list_slice(html: str) -> str:
        return html.split('class="user-cards-stack"', 1)[1]

    approved_list = _list_slice(client.get("/club/users/?filter=approved").content.decode("utf-8"))
    assert f'id="user-row-{approved_trainee_user.pk}"' in approved_list
    assert f'id="user-row-{trainee_user.pk}"' not in approved_list
    assert f'id="user-row-{club_admin_user.pk}"' not in approved_list

    public_list = _list_slice(client.get("/club/users/?filter=public").content.decode("utf-8"))
    assert f'id="user-row-{trainee_user.pk}"' in public_list
    assert f'id="user-row-{approved_trainee_user.pk}"' not in public_list

    admins_list = _list_slice(client.get("/club/users/?filter=admins").content.decode("utf-8"))
    assert f'id="user-row-{club_admin_user.pk}"' in admins_list
    assert f'id="user-row-{trainee_user.pk}"' not in admins_list

    inactive_list = _list_slice(client.get("/club/users/?filter=inactive").content.decode("utf-8"))
    assert f'id="user-row-{inactive.pk}"' in inactive_list

    search_list = _list_slice(client.get("/club/users/?q=sleeping").content.decode("utf-8"))
    assert f'id="user-row-{inactive.pk}"' in search_list
    assert f'id="user-row-{trainee_user.pk}"' not in search_list


def test_admin_user_creation_validates_username_and_system_budget_rejects_int32_overflow(
    client, db, superadmin_user
):
    client.force_login(superadmin_user)

    # Invalid username with spaces rejected cleanly (not created)
    client.post(
        "/club/users/create",
        {"username": "bad name with spaces", "password": "ValidPassword!2026"},
    )
    assert not User.objects.filter(username="bad name with spaces").exists()

    # Budget override exceeding PostgreSQL int4 max (2147483647) rejected cleanly by form
    resp = client.post(
        "/club/system/",
        {
            "ai_access_mode": "open",
            "allow_public_signup": "on",
            "daily_ai_budget_override": "999999999999",
        },
    )
    assert resp.status_code == 200
    assert SiteControl.get_solo().daily_ai_budget_override is None

    # No literal backticks in users_list.html checkbox label
    users_html = client.get("/club/users/").content.decode("utf-8")
    assert "`is_approved_by_club`" not in users_html
