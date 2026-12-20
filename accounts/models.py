from __future__ import annotations

from django.conf import settings
from django.contrib.auth.models import AbstractUser
from django.db import IntegrityError, models
from django.utils.crypto import salted_hmac

DEFAULT_ELO_RATING = 800
MAX_SEEN_SOURCE_IDS = 500


class User(AbstractUser):
    """1:1 Django user with role flags, club approval, and compact trainer stats."""

    is_approved_by_club = models.BooleanField(default=False, db_index=True)
    elo_rating = models.PositiveSmallIntegerField(default=DEFAULT_ELO_RATING)
    total_solved = models.PositiveIntegerField(default=0)
    session_epoch = models.PositiveSmallIntegerField(default=0)
    seen_source_ids = models.JSONField(default=list, blank=True)

    @property
    def is_club_admin(self) -> bool:
        return bool(self.is_staff or self.is_superuser)

    @property
    def has_club_access(self) -> bool:
        return bool(self.is_approved_by_club or self.is_staff or self.is_superuser)

    @property
    def role_label(self) -> str:
        if self.is_superuser:
            return "Superadmin"
        if self.is_staff:
            return "Admin"
        return "Trainee"

    def get_session_auth_hash(self) -> str:
        """Include session_epoch so deactivation permanently revokes signed cookies."""
        key_salt = "accounts.models.User.get_session_auth_hash"
        return salted_hmac(
            key_salt,
            f"{self.password}:{self.session_epoch}",
            algorithm="sha256",
        ).hexdigest()

    def get_session_auth_fallback_hash(self):
        for fallback_secret in settings.SECRET_KEY_FALLBACKS:
            yield salted_hmac(
                "accounts.models.User.get_session_auth_hash",
                f"{self.password}:{self.session_epoch}",
                secret=fallback_secret,
                algorithm="sha256",
            ).hexdigest()

    def save(self, *args, **kwargs) -> None:
        if self.is_superuser:
            self.is_staff = True
            self.is_approved_by_club = True
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                merged = set(update_fields)
                merged.update({"is_staff", "is_approved_by_club"})
                kwargs["update_fields"] = list(merged)
        super().save(*args, **kwargs)


class SiteControl(models.Model):
    """Single-row runtime control table for Superadmin safe mode and quota switches."""

    class AIAccessMode(models.TextChoices):
        OPEN = "open", "Open (Guests & All Accounts)"
        CLUB_ONLY = "club_only", "Club Only (Approved Members & Admins)"
        SAFE_MODE = "safe_mode", "Safe Mode (All AI Calls Paused)"

    id = models.PositiveSmallIntegerField(primary_key=True, default=1, editable=False)
    ai_access_mode = models.CharField(
        max_length=16,
        choices=AIAccessMode.choices,
        default=AIAccessMode.OPEN,
    )
    allow_public_signup = models.BooleanField(default=True)
    daily_ai_budget_override = models.PositiveIntegerField(null=True, blank=True)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
    )
    updated_at = models.DateTimeField(auto_now=True)

    @classmethod
    def get_solo(cls) -> SiteControl:
        obj = cls.objects.filter(pk=1).first()
        if obj is not None:
            return obj
        try:
            obj, _ = cls.objects.get_or_create(pk=1)
            return obj
        except IntegrityError:
            return cls.objects.get(pk=1)

    def __str__(self) -> str:
        return f"SiteControl(mode={self.ai_access_mode}, signup={self.allow_public_signup})"
