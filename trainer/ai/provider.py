from __future__ import annotations

import json
import random
import threading
import time
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from django.conf import settings
from pydantic import BaseModel, ValidationError

from trainer.ai.schemas import CoachReplySchema, GeneratedPuzzleSchema

T = TypeVar("T", bound=BaseModel)


class AIGenerationError(Exception):
    """Raised when the LLM fails to produce valid structured output."""


class AIRateLimitError(AIGenerationError):
    """Raised when both primary and fallback models are rate-limited (HTTP 429)."""


class LLMProvider(Protocol):
    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        response_model: type[T],
    ) -> T: ...


def _is_rate_limit_error(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status_code == 429:
        return True
    msg = str(exc).lower()
    return "429" in msg or "resource_exhausted" in msg or "rate limit" in msg or "quota" in msg


def _is_transient_failover_error(exc: Exception) -> bool:
    if _is_rate_limit_error(exc):
        return True
    if isinstance(exc, TimeoutError):
        return True
    cls_name = type(exc).__name__.lower()
    if "timeout" in cls_name or "connection" in cls_name:
        return True
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status_code in (408, 500, 502, 503, 504, 529):
        return True
    msg = str(exc).lower()
    return any(
        needle in msg
        for needle in (
            "timed out",
            "timeout",
            "503",
            "502",
            "504",
            "529",
            "high demand",
            "unavailable",
            "overloaded",
        )
    )


class GeminiProvider:
    """Google Gemini Interactions API provider with concurrency queue, failover + cooldown, and 1 schema retry."""

    def __init__(
        self,
        *,
        api_key: str,
        primary_model: str = "gemini-3.8-flash",
        fallback_model: str = "gemini-3.5-flash-lite,gemini-3.1-flash-lite",
        max_concurrency: int = 4,
        timeout: float = 20.0,
        thinking_level: str = "medium",
        primary_cooldown_seconds: float = 60.0,
        client: Any | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api_key = api_key
        self.primary_model = primary_model.strip()
        self.fallback_models = [
            m.strip()
            for m in (fallback_model or "").split(",")
            if m.strip() and m.strip() != self.primary_model
        ]
        self.fallback_model = self.fallback_models[0] if self.fallback_models else ""
        self._semaphore = threading.Semaphore(max(1, max_concurrency))
        self._timeout = timeout
        self._thinking_level = (thinking_level or "").strip()
        self._primary_cooldown_seconds = primary_cooldown_seconds
        self._primary_cooldown_until = 0.0
        self._client = client
        self._sleep = sleep_fn
        self._clock = clock

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise AIGenerationError(
                "GEMINI_API_KEY is not configured. Add it to your .env file to enable AI puzzles."
            )
        from google import genai

        # Disable SDK's built-in 5x retry loop so timeout/503/429 fails over cleanly to fallback_model
        self._client = genai.Client(
            api_key=self._api_key,
            http_options={"retry_options": {"attempts": 1}},
        )
        return self._client

    def _invoke_model(
        self,
        *,
        model: str,
        prompt: str,
        system_instruction: str,
        schema: dict[str, Any],
    ) -> str:
        client = self._get_client()
        kwargs: dict[str, Any] = {
            "model": model,
            "system_instruction": system_instruction,
            "input": prompt,
            "store": False,
            "timeout": self._timeout,
            "response_format": {
                "type": "text",
                "mime_type": "application/json",
                "schema": schema,
            },
        }
        if self._thinking_level:
            kwargs["generation_config"] = {"thinking_level": self._thinking_level}
        interaction = client.interactions.create(**kwargs)
        output_text = getattr(interaction, "output_text", None)
        return str(output_text or "")

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        response_model: type[T],
    ) -> T:
        schema = response_model.model_json_schema()
        has_distinct_fallback = bool(self.fallback_models)

        with self._semaphore:
            now = self._clock()
            if has_distinct_fallback and now < self._primary_cooldown_until:
                models_to_try = list(self.fallback_models)
            else:
                models_to_try = [self.primary_model, *self.fallback_models]

            last_error: Exception | None = None
            all_rate_limited = True

            for model_idx, model in enumerate(models_to_try):
                if model_idx > 0:
                    # Brief jittered backoff before failover
                    self._sleep(random.uniform(0.25, 0.75))

                for schema_attempt in range(2):
                    attempt_prompt = prompt
                    if schema_attempt == 1:
                        attempt_prompt = (
                            f"{prompt}\n\n"
                            "IMPORTANT: Your previous response failed strict JSON schema validation. "
                            "Return ONLY valid JSON strictly satisfying every required field and constraint."
                        )
                    try:
                        raw_text = self._invoke_model(
                            model=model,
                            prompt=attempt_prompt,
                            system_instruction=system_instruction,
                            schema=schema,
                        )
                    except Exception as exc:
                        last_error = exc
                        if _is_transient_failover_error(exc):
                            if not _is_rate_limit_error(exc):
                                all_rate_limited = False
                            if (
                                model == self.primary_model
                                and has_distinct_fallback
                                and self._primary_cooldown_seconds > 0
                            ):
                                self._primary_cooldown_until = (
                                    self._clock() + self._primary_cooldown_seconds
                                )
                            break  # Fail over to fallback model immediately
                        all_rate_limited = False
                        raise AIGenerationError(f"Gemini request failed: {exc}") from exc

                    all_rate_limited = False
                    if not raw_text.strip():
                        last_error = AIGenerationError(f"Model '{model}' returned an empty response.")
                        if schema_attempt == 0:
                            continue
                        raise last_error
                    try:
                        return response_model.model_validate_json(raw_text)
                    except (ValidationError, json.JSONDecodeError, ValueError) as exc:
                        last_error = exc
                        if schema_attempt == 0:
                            continue
                        raise AIGenerationError(
                            f"Model output failed validation after retry: {exc}"
                        ) from exc

            if all_rate_limited and last_error is not None:
                raise AIRateLimitError(
                    "The AI coach is momentarily busy (free-tier rate limit). Please retry in a few seconds."
                ) from last_error
            raise AIGenerationError(f"AI generation failed: {last_error}")


class FakeLLMProvider:
    """Deterministic offline provider for unit and integration tests."""

    def __init__(
        self,
        *,
        puzzle_factory: Callable[[str], GeneratedPuzzleSchema] | None = None,
        coach_factory: Callable[[str], CoachReplySchema] | None = None,
    ) -> None:
        self._puzzle_factory = puzzle_factory
        self._coach_factory = coach_factory
        self.calls: list[tuple[type[BaseModel], str]] = []

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        response_model: type[T],
    ) -> T:
        self.calls.append((response_model, prompt))
        if response_model is GeneratedPuzzleSchema:
            if self._puzzle_factory is not None:
                return self._puzzle_factory(prompt)  # type: ignore[return-value]
            return GeneratedPuzzleSchema(
                brief="There are N items in a row with values a_i. Choose a subset maximizing total score without picking adjacent items. Constraints: N <= 2e5, 2s.",
                focus_prompt="What DP transition updates dp[i] from previous states in O(1)?",
                topics=["dp"],
                cpp_snippet=(
                    "vector<long long> dp(n + 1, 0);\n"
                    "dp[1] = a[0];\n"
                    "for (int i = 2; i <= n; i++) {\n"
                    "  // TODO - CODE HERE\n"
                    "}\n"
                ),
                completed_cpp=(
                    "vector<long long> dp(n + 1, 0);\n"
                    "dp[1] = a[0];\n"
                    "for (int i = 2; i <= n; i++) {\n"
                    "  dp[i] = max(dp[i - 1], dp[i - 2] + a[i - 1]);\n"
                    "}\n"
                ),
                hints=[
                    "At each index i, you either skip item i or take it and skip i-1.",
                    "Compare dp[i - 1] against dp[i - 2] + a[i - 1].",
                ],
                takeaway="Taking max(dp[i-1], dp[i-2] + a[i-1]) captures the skip-or-take choice in O(N) time and space.",
                rubric={
                    "core_insight": "dp[i] = max(dp[i-1], dp[i-2] + a[i-1])",
                    "required_complexity": "O(N)",
                    "common_mistakes": ["Using O(N^2) inner scan"],
                    "valid_alternatives": ["O(1) space rolling variables prev1, prev2"],
                },
            )  # type: ignore[return-value]
        if response_model is CoachReplySchema:
            if self._coach_factory is not None:
                return self._coach_factory(prompt)  # type: ignore[return-value]
            return CoachReplySchema(
                status="partial",
                feedback="Close—check how you combine the skip case and take case in O(1).",
                missed_aspect="incomplete",
            )  # type: ignore[return-value]
        raise AIGenerationError(f"Unsupported response_model in FakeLLMProvider: {response_model}")


_DEFAULT_PROVIDER_LOCK = threading.Lock()
_DEFAULT_PROVIDER: LLMProvider | None = None


def get_default_provider() -> LLMProvider:
    global _DEFAULT_PROVIDER
    with _DEFAULT_PROVIDER_LOCK:
        if _DEFAULT_PROVIDER is None:
            _DEFAULT_PROVIDER = GeminiProvider(
                api_key=settings.GEMINI_API_KEY,
                primary_model=settings.GEMINI_MODEL,
                fallback_model=settings.GEMINI_FALLBACK_MODEL,
                max_concurrency=settings.AI_MAX_CONCURRENCY,
                timeout=settings.AI_TIMEOUT_SECONDS,
                thinking_level=settings.GEMINI_THINKING_LEVEL,
            )
        return _DEFAULT_PROVIDER
