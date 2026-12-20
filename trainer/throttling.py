from __future__ import annotations

import math
import secrets
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from django.conf import settings
from django.http import HttpRequest
from django.utils import timezone

from accounts.models import SiteControl
from trainer.models import DailyAIUsage

CLIENT_COOKIE_NAME = "cp_client_id"
WINDOW_SECONDS = 60.0

ThrottleReason = Literal[
    "ok",
    "client_rate_limit",
    "ip_rate_limit",
    "daily_budget_exceeded",
    "safe_mode",
    "club_only_cutoff",
]


@dataclass(frozen=True)
class ThrottleDecision:
    allowed: bool
    retry_after_seconds: int
    reason: ThrottleReason


class SlidingWindowLimiter:
    """Thread-safe in-process sliding-window rate limiter with injectable clock."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = {}

    def _prune(self, bucket: deque[float], cutoff: float) -> None:
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def check_and_record(
        self,
        checks: list[tuple[str, int, ThrottleReason]],
        *,
        window_seconds: float = WINDOW_SECONDS,
    ) -> ThrottleDecision:
        now = self._clock()
        cutoff = now - window_seconds
        with self._lock:
            # Periodic cleanup if buckets grow large
            if len(self._buckets) > 4096:
                stale_keys = [
                    k for k, dq in self._buckets.items() if not dq or dq[-1] <= cutoff
                ]
                for key in stale_keys:
                    del self._buckets[key]

            # Evaluate all limits before recording so a rejected call doesn't pollute sibling buckets
            for key, limit, reason in checks:
                bucket = self._buckets.get(key)
                if bucket is not None:
                    self._prune(bucket, cutoff)
                    if len(bucket) >= limit:
                        retry_after = max(1, math.ceil(window_seconds - (now - bucket[0])))
                        return ThrottleDecision(
                            allowed=False,
                            retry_after_seconds=retry_after,
                            reason=reason,
                        )

            for key, _, _ in checks:
                bucket = self._buckets.setdefault(key, deque())
                bucket.append(now)

            return ThrottleDecision(allowed=True, retry_after_seconds=0, reason="ok")


_DEFAULT_LIMITER = SlidingWindowLimiter()


def get_default_limiter() -> SlidingWindowLimiter:
    return _DEFAULT_LIMITER


def effective_daily_ai_budget(site_control: SiteControl | None = None) -> int:
    control = site_control if site_control is not None else SiteControl.get_solo()
    if control.daily_ai_budget_override is not None:
        return int(control.daily_ai_budget_override)
    return int(getattr(settings, "DAILY_AI_BUDGET", 900))


def is_daily_budget_exceeded(site_control: SiteControl | None = None) -> bool:
    budget = effective_daily_ai_budget(site_control)
    usage = DailyAIUsage.objects.filter(date=timezone.localdate()).first()
    total = usage.total_calls if usage is not None else 0
    return total >= budget


def check_ai_request_allowed(
    client_token: str,
    ip_address: str,
    *,
    user: Any = None,
    limiter: SlidingWindowLimiter | None = None,
    check_daily_budget: bool = True,
) -> ThrottleDecision:
    site_control = SiteControl.get_solo()

    if site_control.ai_access_mode == SiteControl.AIAccessMode.SAFE_MODE:
        return ThrottleDecision(
            allowed=False,
            retry_after_seconds=3600,
            reason="safe_mode",
        )

    if site_control.ai_access_mode == SiteControl.AIAccessMode.CLUB_ONLY:
        has_access = bool(
            user is not None
            and getattr(user, "is_authenticated", False)
            and getattr(user, "has_club_access", False)
        )
        if not has_access:
            return ThrottleDecision(
                allowed=False,
                retry_after_seconds=3600,
                reason="club_only_cutoff",
            )

    if check_daily_budget and is_daily_budget_exceeded(site_control):
        return ThrottleDecision(
            allowed=False,
            retry_after_seconds=3600,
            reason="daily_budget_exceeded",
        )

    active_limiter = limiter or _DEFAULT_LIMITER
    client_limit = getattr(settings, "CLIENT_AI_LIMIT_PER_MIN", 12)
    ip_limit = getattr(settings, "IP_AI_LIMIT_PER_MIN", 240)
    if user is not None and getattr(user, "is_authenticated", False):
        actor_key = f"user:{user.pk}"
    else:
        actor_key = f"client:{client_token}"

    return active_limiter.check_and_record(
        [
            (actor_key, client_limit, "client_rate_limit"),
            (f"ip:{ip_address}", ip_limit, "ip_rate_limit"),
        ]
    )


def get_or_create_client_token(request: HttpRequest) -> tuple[str, bool]:
    existing = (request.COOKIES.get(CLIENT_COOKIE_NAME) or "").strip()
    if len(existing) >= 16 and len(existing) <= 64:
        return existing, False
    return secrets.token_urlsafe(18), True


def get_client_ip(request: HttpRequest) -> str:
    forwarded = request.META.get("HTTP_X_FORWARDED_FOR", "").strip()
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.META.get("REMOTE_ADDR", "127.0.0.1").strip() or "127.0.0.1"
