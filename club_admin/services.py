from __future__ import annotations

from pathlib import Path
from typing import Any

from django.contrib.auth import get_user_model
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, connection, transaction
from django.db.models import Count, Q
from django.utils import timezone

from accounts.models import SiteControl
from trainer.models import DailyAIUsage, Pack, Puzzle, SourceProblem, UserPuzzleProgress
from trainer.throttling import effective_daily_ai_budget

User = get_user_model()

SUPABASE_FREE_LIMIT_BYTES = 500 * 1024 * 1024
MAX_INT32 = 2_147_483_647


def create_user_by_admin(
    actor,
    *,
    username: str,
    password: str,
    email: str = "",
    first_name: str = "",
    is_approved_by_club: bool = True,
    make_admin: bool = False,
):
    if not actor.is_club_admin:
        raise PermissionDenied("Club Admin access is required to create accounts.")
    if make_admin and not actor.is_superuser:
        raise PermissionDenied("Only the Superadmin can create Club Admin accounts.")

    cleaned_username = (username or "").strip()
    if not cleaned_username:
        raise ValueError("Username is required.")
    User.username_validator(cleaned_username)
    if User.objects.filter(username=cleaned_username).exists():
        raise ValueError(f"Username '{cleaned_username}' is already taken.")

    effective_approved = True if make_admin else bool(is_approved_by_club)
    candidate = User(
        username=cleaned_username,
        email=(email or "").strip(),
        first_name=(first_name or "").strip(),
        is_staff=bool(make_admin),
        is_superuser=False,
        is_approved_by_club=effective_approved,
    )
    validate_password(password, user=candidate)
    candidate.set_password(password)
    try:
        candidate.save()
    except IntegrityError as exc:
        raise ValueError(f"Username '{cleaned_username}' is already taken.") from exc
    return candidate


def toggle_club_approval(actor, target_user_id: int, *, approved: bool | None = None):
    if not actor.is_club_admin:
        raise PermissionDenied("Club Admin access is required.")

    with transaction.atomic():
        target = User.objects.select_for_update().get(pk=target_user_id)
        if target.is_club_admin:
            raise PermissionDenied("Club Admins and Superadmins always have club access.")
        next_val = (not target.is_approved_by_club) if approved is None else bool(approved)
        target.is_approved_by_club = next_val
        target.save(update_fields=["is_approved_by_club"])
        return target


def set_user_active(actor, target_user_id: int, *, is_active: bool):
    if not actor.is_club_admin:
        raise PermissionDenied("Club Admin access is required.")

    with transaction.atomic():
        target = User.objects.select_for_update().get(pk=target_user_id)
        if target.pk == actor.pk:
            raise PermissionDenied("You cannot deactivate your own account.")
        if target.is_superuser:
            raise PermissionDenied("Superadmin accounts cannot be deactivated here.")
        if target.is_staff and not actor.is_superuser:
            raise PermissionDenied("Only the Superadmin can activate or deactivate Club Admins.")

        target.is_active = bool(is_active)
        update_fields = ["is_active"]
        if not target.is_active:
            target.session_epoch = (target.session_epoch + 1) % 32767
            update_fields.append("session_epoch")
        target.save(update_fields=update_fields)
        return target


def set_user_admin_role(actor, target_user_id: int, *, is_staff: bool):
    if not actor.is_superuser:
        raise PermissionDenied("Only the Superadmin can promote or demote Club Admins.")

    with transaction.atomic():
        target = User.objects.select_for_update().get(pk=target_user_id)
        if target.pk == actor.pk:
            raise PermissionDenied("You cannot change your own role.")
        if target.is_superuser:
            raise PermissionDenied("Cannot modify another Superadmin's role.")

        target.is_staff = bool(is_staff)
        update_fields = ["is_staff"]
        if target.is_staff and not target.is_approved_by_club:
            target.is_approved_by_club = True
            update_fields.append("is_approved_by_club")
        target.save(update_fields=update_fields)
        return target


def reset_user_password_by_admin(actor, target_user_id: int, *, new_password: str):
    if not actor.is_club_admin:
        raise PermissionDenied("Club Admin access is required.")

    with transaction.atomic():
        target = User.objects.select_for_update().get(pk=target_user_id)
        if target.is_superuser:
            raise PermissionDenied("Superadmin passwords must be changed from Account Settings.")
        if target.is_staff and not actor.is_superuser:
            raise PermissionDenied("Only the Superadmin can reset a Club Admin's password.")

        validate_password(new_password, user=target)
        target.set_password(new_password)
        target.save(update_fields=["password"])
        return target


def delete_user_by_superadmin(actor, target_user_id: int) -> str:
    if not actor.is_superuser:
        raise PermissionDenied("Only the Superadmin can permanently delete accounts.")

    with transaction.atomic():
        target = User.objects.select_for_update().get(pk=target_user_id)
        if target.pk == actor.pk:
            raise PermissionDenied("You cannot delete your own account.")
        if target.is_superuser:
            raise PermissionDenied("Superadmin accounts cannot be deleted here.")
        username = target.username
        target.delete()
        return username


def update_site_control(
    actor,
    *,
    ai_access_mode: str,
    allow_public_signup: bool,
    daily_ai_budget_override: int | None,
) -> SiteControl:
    if not actor.is_superuser:
        raise PermissionDenied("Only the Superadmin can update system controls.")

    valid_modes = set(SiteControl.AIAccessMode.values)
    if ai_access_mode not in valid_modes:
        raise ValueError(f"Invalid AI access mode: {ai_access_mode}")
    if daily_ai_budget_override is not None and not (0 <= daily_ai_budget_override <= MAX_INT32):
        raise ValueError(f"Daily AI budget override must be between 0 and {MAX_INT32}.")

    with transaction.atomic():
        control = SiteControl.get_solo()
        control = SiteControl.objects.select_for_update().get(pk=control.pk)
        control.ai_access_mode = ai_access_mode
        control.allow_public_signup = bool(allow_public_signup)
        control.daily_ai_budget_override = daily_ai_budget_override
        control.updated_by = actor
        control.save(
            update_fields=[
                "ai_access_mode",
                "allow_public_signup",
                "daily_ai_budget_override",
                "updated_by",
                "updated_at",
            ]
        )
        return control


def _measure_database_size_bytes() -> int | None:
    try:
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute("SELECT pg_database_size(current_database())")
                row = cursor.fetchone()
                return int(row[0]) if row and row[0] is not None else None
        if connection.vendor == "sqlite":
            db_name = str(connection.settings_dict.get("NAME", "") or "")
            if not db_name or db_name == ":memory:" or db_name.startswith("file:memorydb"):
                return None
            db_path = Path(db_name)
            return db_path.stat().st_size if db_path.is_file() else None
    except Exception:
        return None
    return None


def _fetch_table_counts_and_db_size() -> tuple[int, int, int, int, int | None]:
    qn = connection.ops.quote_name
    t_source = qn(SourceProblem._meta.db_table)
    t_puzzle = qn(Puzzle._meta.db_table)
    t_pack = qn(Pack._meta.db_table)
    t_progress = qn(UserPuzzleProgress._meta.db_table)
    counts_select = (
        f"(SELECT COUNT(*) FROM {t_source}), "
        f"(SELECT COUNT(*) FROM {t_puzzle}), "
        f"(SELECT COUNT(*) FROM {t_pack}), "
        f"(SELECT COUNT(*) FROM {t_progress})"
    )

    if connection.vendor == "postgresql":
        try:
            with connection.cursor() as cursor:
                cursor.execute(f"SELECT {counts_select}, pg_database_size(current_database())")
                row = cursor.fetchone()
                if row is not None:
                    db_size = int(row[4]) if row[4] is not None else None
                    return int(row[0]), int(row[1]), int(row[2]), int(row[3]), db_size
        except Exception:
            pass

    with connection.cursor() as cursor:
        cursor.execute(f"SELECT {counts_select}")
        row = cursor.fetchone()
    if row is not None:
        return (
            int(row[0]),
            int(row[1]),
            int(row[2]),
            int(row[3]),
            _measure_database_size_bytes(),
        )
    return (
        SourceProblem.objects.count(),
        Puzzle.objects.count(),
        Pack.objects.count(),
        UserPuzzleProgress.objects.count(),
        _measure_database_size_bytes(),
    )


def get_dashboard_summary(*, include_ai_usage: bool = False) -> dict[str, Any]:
    site_control = SiteControl.get_solo()
    trainee_counts = User.objects.filter(is_staff=False, is_superuser=False).aggregate(
        approved_trainees=Count("id", filter=Q(is_approved_by_club=True)),
        unapproved_trainees=Count("id", filter=Q(is_approved_by_club=False)),
    )
    summary: dict[str, Any] = {
        "site_control": site_control,
        "approved_trainees": trainee_counts["approved_trainees"],
        "unapproved_trainees": trainee_counts["unapproved_trainees"],
        "packs": Pack.objects.count(),
    }
    if include_ai_usage:
        today = timezone.localdate()
        usage = DailyAIUsage.objects.filter(date=today).first()
        summary["total_ai_calls"] = usage.total_calls if usage else 0
        summary["effective_daily_budget"] = effective_daily_ai_budget(site_control)
    return summary


def get_system_health_snapshot(*, site_control: SiteControl | None = None) -> dict[str, Any]:
    control = site_control if site_control is not None else SiteControl.get_solo()
    today = timezone.localdate()
    usage = DailyAIUsage.objects.filter(date=today).first()
    gen_calls = usage.generation_calls if usage else 0
    coach_calls = usage.coaching_calls if usage else 0
    total_calls = gen_calls + coach_calls
    effective_budget = effective_daily_ai_budget(control)

    user_counts = User.objects.aggregate(
        superadmin_count=Count("id", filter=Q(is_superuser=True)),
        admin_count=Count("id", filter=Q(is_staff=True, is_superuser=False)),
        approved_trainees=Count(
            "id",
            filter=Q(is_staff=False, is_superuser=False, is_approved_by_club=True),
        ),
        unapproved_trainees=Count(
            "id",
            filter=Q(is_staff=False, is_superuser=False, is_approved_by_club=False),
        ),
        inactive_users=Count("id", filter=Q(is_active=False)),
    )
    superadmin_count = user_counts["superadmin_count"]
    admin_count = user_counts["admin_count"]
    approved_trainees = user_counts["approved_trainees"]
    unapproved_trainees = user_counts["unapproved_trainees"]
    total_users = superadmin_count + admin_count + approved_trainees + unapproved_trainees
    inactive_users = user_counts["inactive_users"]

    (
        source_problems,
        puzzles,
        packs,
        progress_rows,
        db_size_bytes,
    ) = _fetch_table_counts_and_db_size()
    db_size_mb = round(db_size_bytes / (1024 * 1024), 2) if db_size_bytes is not None else None
    db_usage_pct = (
        min(100.0, round((db_size_bytes / SUPABASE_FREE_LIMIT_BYTES) * 100, 1))
        if db_size_bytes is not None
        else None
    )

    return {
        "site_control": control,
        "today_date": today,
        "generation_calls": gen_calls,
        "coaching_calls": coach_calls,
        "total_ai_calls": total_calls,
        "effective_daily_budget": effective_budget,
        "superadmin_count": superadmin_count,
        "admin_count": admin_count,
        "approved_trainees": approved_trainees,
        "unapproved_trainees": unapproved_trainees,
        "total_users": total_users,
        "inactive_users": inactive_users,
        "source_problems": source_problems,
        "puzzles": puzzles,
        "packs": packs,
        "progress_rows": progress_rows,
        "db_vendor": connection.vendor,
        "db_size_bytes": db_size_bytes,
        "db_size_mb": db_size_mb,
        "db_limit_mb": 500,
        "db_usage_pct": db_usage_pct,
    }
