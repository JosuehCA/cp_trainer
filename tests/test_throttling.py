from __future__ import annotations

from django.test import RequestFactory
from django.utils import timezone

from accounts.models import SiteControl
from trainer.models import DailyAIUsage
from trainer.throttling import (
    SlidingWindowLimiter,
    check_ai_request_allowed,
    effective_daily_ai_budget,
    get_client_ip,
    get_or_create_client_token,
)


def test_forty_school_wifi_students_same_ip_not_blocked_while_single_client_throttled(db):
    now = {"t": 1000.0}
    limiter = SlidingWindowLimiter(clock=lambda: now["t"])
    school_ip = "203.0.113.10"

    # 40 distinct students behind the same school Wi-Fi NAT IP making 3 AI calls each (=120 calls/min)
    for student_idx in range(40):
        token = f"student-{student_idx}"
        for _ in range(3):
            decision = check_ai_request_allowed(token, school_ip, limiter=limiter)
            assert decision.allowed is True
            assert decision.reason == "ok"

    # One runaway client tab exceeding per-client cap (12/min) is throttled
    spammer = "spammer-tab"
    for _ in range(12):
        assert check_ai_request_allowed(spammer, school_ip, limiter=limiter).allowed is True
    blocked = check_ai_request_allowed(spammer, school_ip, limiter=limiter)
    assert blocked.allowed is False
    assert blocked.reason == "client_rate_limit"
    assert blocked.retry_after_seconds >= 1

    # Advancing clock 61s clears the sliding window
    now["t"] += 61.0
    assert check_ai_request_allowed(spammer, school_ip, limiter=limiter).allowed is True


def test_nat_ip_ceiling_blocks_extreme_flood(db, settings):
    settings.CLIENT_AI_LIMIT_PER_MIN = 50
    settings.IP_AI_LIMIT_PER_MIN = 10
    limiter = SlidingWindowLimiter(clock=lambda: 500.0)
    ip = "198.51.100.7"

    for idx in range(10):
        assert check_ai_request_allowed(f"c-{idx}", ip, limiter=limiter).allowed is True

    blocked = check_ai_request_allowed("c-11", ip, limiter=limiter)
    assert blocked.allowed is False
    assert blocked.reason == "ip_rate_limit"
    assert blocked.retry_after_seconds >= 1


def test_daily_ai_budget_circuit_breaker_uses_persisted_db_usage(db, settings):
    settings.DAILY_AI_BUDGET = 20
    DailyAIUsage.objects.create(
        date=timezone.localdate(),
        generation_calls=8,
        coaching_calls=12,
    )
    fresh_limiter = SlidingWindowLimiter(clock=lambda: 100.0)
    decision = check_ai_request_allowed("fresh-student", "192.0.2.5", limiter=fresh_limiter)
    assert decision.allowed is False
    assert decision.reason == "daily_budget_exceeded"


def test_site_control_safe_mode_blocks_everyone_including_superadmin(
    db, superadmin_user, approved_trainee_user
):
    control = SiteControl.get_solo()
    control.ai_access_mode = SiteControl.AIAccessMode.SAFE_MODE
    control.save()

    limiter = SlidingWindowLimiter(clock=lambda: 100.0)
    for actor in (None, approved_trainee_user, superadmin_user):
        decision = check_ai_request_allowed("tok", "192.0.2.1", user=actor, limiter=limiter)
        assert decision.allowed is False
        assert decision.reason == "safe_mode"


def test_site_control_club_only_allows_approved_and_admins_blocks_guest_and_public(
    db, trainee_user, approved_trainee_user, club_admin_user, superadmin_user
):
    control = SiteControl.get_solo()
    control.ai_access_mode = SiteControl.AIAccessMode.CLUB_ONLY
    control.save()

    limiter = SlidingWindowLimiter(clock=lambda: 100.0)
    for blocked_actor in (None, trainee_user):
        decision = check_ai_request_allowed("tok", "192.0.2.2", user=blocked_actor, limiter=limiter)
        assert decision.allowed is False
        assert decision.reason == "club_only_cutoff"

    for allowed_actor in (approved_trainee_user, club_admin_user, superadmin_user):
        decision = check_ai_request_allowed("tok", "192.0.2.2", user=allowed_actor, limiter=limiter)
        assert decision.allowed is True
        assert decision.reason == "ok"


def test_site_control_daily_budget_override_overrides_env_including_zero(db, settings):
    settings.DAILY_AI_BUDGET = 900
    control = SiteControl.get_solo()
    assert effective_daily_ai_budget(control) == 900

    control.daily_ai_budget_override = 0
    control.save()
    assert effective_daily_ai_budget(control) == 0

    limiter = SlidingWindowLimiter(clock=lambda: 100.0)
    decision = check_ai_request_allowed("tok", "192.0.2.3", limiter=limiter)
    assert decision.allowed is False
    assert decision.reason == "daily_budget_exceeded"


def test_authenticated_user_rate_limit_keys_by_user_id_across_cookies(
    db, settings, approved_trainee_user
):
    settings.CLIENT_AI_LIMIT_PER_MIN = 2
    limiter = SlidingWindowLimiter(clock=lambda: 200.0)

    assert check_ai_request_allowed(
        "cookie-tab-1", "192.0.2.4", user=approved_trainee_user, limiter=limiter
    ).allowed is True
    assert check_ai_request_allowed(
        "cookie-tab-2", "192.0.2.4", user=approved_trainee_user, limiter=limiter
    ).allowed is True
    blocked = check_ai_request_allowed(
        "cookie-tab-3", "192.0.2.4", user=approved_trainee_user, limiter=limiter
    )
    assert blocked.allowed is False
    assert blocked.reason == "client_rate_limit"


def test_client_token_and_ip_extraction():
    rf = RequestFactory()
    req_new = rf.get("/", HTTP_X_FORWARDED_FOR="198.51.100.1, 10.0.0.1")
    token, created = get_or_create_client_token(req_new)
    assert created is True
    assert len(token) >= 16
    assert get_client_ip(req_new) == "198.51.100.1"

    req_existing = rf.get("/")
    req_existing.COOKIES["cp_client_id"] = token
    token2, created2 = get_or_create_client_token(req_existing)
    assert created2 is False
    assert token2 == token
