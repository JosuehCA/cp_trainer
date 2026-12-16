from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable
from typing import Any, Protocol, TypeVar

from django.conf import settings
from pydantic import BaseModel, ValidationError

from trainer.ai.schemas import (
    CoachReplySchema,
    CoachReplyWithTakeawaySchema,
    HintsSchema,
    TakeawaySchema,
)
from trainer.config import DEFAULT_OPENAI_MODEL, DEFAULT_REASONING_EFFORT_COACH

T = TypeVar("T", bound=BaseModel)

logger = logging.getLogger(__name__)


class AIGenerationError(Exception):
    """Raised when the LLM fails to produce valid structured output."""


class AIRateLimitError(AIGenerationError):
    """Raised when the upstream LLM API rate-limits requests (HTTP 429)."""


class LLMProvider(Protocol):
    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        response_model: type[T],
        *,
        reasoning_effort: str | None = None,
    ) -> T: ...


def _is_rate_limit_error(exc: Exception) -> bool:
    status_code = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    if status_code == 429:
        return True
    if type(exc).__name__ == "RateLimitError":
        return True
    msg = str(exc).lower()
    return "429" in msg or "rate limit" in msg or "too many requests" in msg or "quota" in msg


def _extract_refusal(response: Any) -> str | None:
    output_items = getattr(response, "output", None) or []
    for item in output_items:
        for content in getattr(item, "content", None) or []:
            refusal = getattr(content, "refusal", None)
            if refusal:
                return str(refusal)
            if getattr(content, "type", None) == "refusal":
                return str(getattr(content, "text", None) or "refusal")
    return None


class OpenAIProvider:
    """OpenAI Responses API provider with Pydantic structured outputs, concurrency semaphore,
    1 schema retry, and INFO-level token usage logging."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = DEFAULT_OPENAI_MODEL,
        base_url: str | None = None,
        default_reasoning_effort: str = DEFAULT_REASONING_EFFORT_COACH,
        max_concurrency: int = 4,
        timeout: float = 20.0,
        client: Any | None = None,
    ) -> None:
        self._api_key = (api_key or "").strip()
        self.model = (model or DEFAULT_OPENAI_MODEL).strip() or DEFAULT_OPENAI_MODEL
        self.base_url = (base_url or "").strip() or None
        self._default_reasoning_effort = (default_reasoning_effort or "").strip()
        self._semaphore = threading.Semaphore(max(1, max_concurrency))
        self._timeout = timeout
        self._client = client

    def _get_client(self) -> Any:
        if self._client is not None:
            return self._client
        if not self._api_key:
            raise AIGenerationError(
                "OPENAI_API_KEY is not configured. Add it to your .env file to enable AI coaching."
            )
        from openai import OpenAI

        client_kwargs: dict[str, Any] = {
            "api_key": self._api_key,
            "timeout": self._timeout,
            "max_retries": 1,
        }
        if self.base_url:
            client_kwargs["base_url"] = self.base_url
        self._client = OpenAI(**client_kwargs)
        return self._client

    def _log_usage(self, response: Any, *, schema_name: str, reasoning_effort: str) -> None:
        usage = getattr(response, "usage", None)
        input_tokens = getattr(usage, "input_tokens", None) if usage is not None else None
        input_details = getattr(usage, "input_tokens_details", None) if usage is not None else None
        cached_tokens = getattr(input_details, "cached_tokens", None) if input_details is not None else None
        output_tokens = getattr(usage, "output_tokens", None) if usage is not None else None
        output_details = getattr(usage, "output_tokens_details", None) if usage is not None else None
        reasoning_tokens = (
            getattr(output_details, "reasoning_tokens", None) if output_details is not None else None
        )
        logger.info(
            "OpenAI usage model=%s schema=%s reasoning_effort=%s "
            "input_tokens=%d cached_tokens=%d output_tokens=%d reasoning_tokens=%d",
            self.model,
            schema_name,
            reasoning_effort or "default",
            int(input_tokens or 0),
            int(cached_tokens or 0),
            int(output_tokens or 0),
            int(reasoning_tokens or 0),
        )

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        response_model: type[T],
        *,
        reasoning_effort: str | None = None,
    ) -> T:
        effort = (
            reasoning_effort if reasoning_effort is not None else self._default_reasoning_effort
        ).strip()

        with self._semaphore:
            client = self._get_client()
            last_error: Exception | None = None

            for schema_attempt in range(2):
                attempt_prompt = prompt
                if schema_attempt == 1:
                    attempt_prompt = (
                        f"{prompt}\n\n"
                        "IMPORTANT: Your previous response failed strict JSON schema validation. "
                        "Return ONLY valid JSON strictly satisfying every required field and constraint."
                    )

                kwargs: dict[str, Any] = {
                    "model": self.model,
                    "instructions": system_instruction,
                    "input": attempt_prompt,
                    "text_format": response_model,
                    "timeout": self._timeout,
                }
                if effort:
                    kwargs["reasoning"] = {"effort": effort}

                try:
                    response = client.responses.parse(**kwargs)
                    billing = response.model_dump().get("billing")
                    print(billing)
                except (ValidationError, json.JSONDecodeError, ValueError) as exc:
                    last_error = exc
                    if schema_attempt == 0:
                        continue
                    raise AIGenerationError(
                        f"Model output failed validation after retry: {exc}"
                    ) from exc
                except Exception as exc:
                    if _is_rate_limit_error(exc):
                        raise AIRateLimitError(
                            "The AI coach is momentarily busy (rate limit). Please retry in a few seconds."
                        ) from exc
                    raise AIGenerationError(f"OpenAI request failed: {exc}") from exc

                self._log_usage(
                    response,
                    schema_name=response_model.__name__,
                    reasoning_effort=effort,
                )

                parsed = getattr(response, "output_parsed", None)
                if isinstance(parsed, response_model):
                    return parsed

                if parsed is not None:
                    try:
                        return response_model.model_validate(parsed)
                    except (ValidationError, ValueError) as exc:
                        last_error = exc
                        if schema_attempt == 0:
                            continue
                        raise AIGenerationError(
                            f"Model output failed validation after retry: {exc}"
                        ) from exc

                refusal = _extract_refusal(response)
                if refusal:
                    last_error = AIGenerationError(f"Model refused structured request: {refusal}")
                    if schema_attempt == 0:
                        continue
                    raise last_error

                raw_text = str(getattr(response, "output_text", "") or "").strip()
                if not raw_text:
                    last_error = AIGenerationError(
                        f"Model '{self.model}' returned an empty response."
                    )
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

            raise AIGenerationError(f"AI generation failed: {last_error}")


_DEFAULT_FAKE_TAKEAWAY = (
    "Define dp[i] as the best score using the first i items. At each item i, either skip it "
    "(dp[i-1]) or take it and add to dp[i-2], giving max(dp[i-1], dp[i-2] + a[i]) in O(N) time and O(1) space."
)


class FakeLLMProvider:
    """Deterministic offline provider for unit and integration tests."""

    def __init__(
        self,
        *,
        hints_factory: Callable[[str], HintsSchema] | None = None,
        takeaway_factory: Callable[[str], TakeawaySchema] | None = None,
        coach_factory: Callable[[str], CoachReplySchema] | None = None,
    ) -> None:
        self._hints_factory = hints_factory
        self._takeaway_factory = takeaway_factory
        self._coach_factory = coach_factory
        self.calls: list[tuple[type[BaseModel], str, str | None]] = []

    def generate_structured(
        self,
        prompt: str,
        system_instruction: str,
        response_model: type[T],
        *,
        reasoning_effort: str | None = None,
    ) -> T:
        self.calls.append((response_model, prompt, reasoning_effort))

        if response_model is HintsSchema:
            if self._hints_factory is not None:
                return self._hints_factory(prompt)  # type: ignore[return-value]
            return HintsSchema(
                hints=[
                    "At each index i, you either skip item i or take it and skip i-1.",
                    "Maintain the best total for prefixes using dp[i] = max(dp[i - 1], dp[i - 2] + a[i]).",
                ]
            )  # type: ignore[return-value]

        if response_model is TakeawaySchema:
            if self._takeaway_factory is not None:
                return self._takeaway_factory(prompt)  # type: ignore[return-value]
            return TakeawaySchema(
                topics=["dp"],
                takeaway=_DEFAULT_FAKE_TAKEAWAY,
            )  # type: ignore[return-value]

        if response_model is CoachReplyWithTakeawaySchema:
            if self._coach_factory is not None:
                reply = self._coach_factory(prompt)
                if isinstance(reply, CoachReplyWithTakeawaySchema):
                    return reply  # type: ignore[return-value]
                is_resolving = reply.status == "solved" or "Attempt 3 of 3" in prompt
                if is_resolving:
                    tk = (
                        self._takeaway_factory(prompt)
                        if self._takeaway_factory is not None
                        else TakeawaySchema(topics=["dp"], takeaway=_DEFAULT_FAKE_TAKEAWAY)
                    )
                    return CoachReplyWithTakeawaySchema(
                        verification_trace=reply.verification_trace,
                        status=reply.status,
                        missed_aspect=reply.missed_aspect,
                        feedback=reply.feedback,
                        takeaway=tk.takeaway,
                        topics=tk.topics,
                    )  # type: ignore[return-value]
                return CoachReplyWithTakeawaySchema(
                    verification_trace=reply.verification_trace,
                    status=reply.status,
                    missed_aspect=reply.missed_aspect,
                    feedback=reply.feedback,
                    takeaway="",
                    topics=[],
                )  # type: ignore[return-value]
            is_final = "Attempt 3 of 3" in prompt
            return CoachReplyWithTakeawaySchema(
                status="partial",
                feedback="Close—check how you combine the skip case and take case in O(1).",
                missed_aspect="incomplete",
                takeaway=_DEFAULT_FAKE_TAKEAWAY if is_final else "",
                topics=["dp"] if is_final else [],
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
            _DEFAULT_PROVIDER = OpenAIProvider(
                api_key=settings.OPENAI_API_KEY,
                model=settings.OPENAI_MODEL,
                base_url=settings.OPENAI_BASE_URL,
                default_reasoning_effort=settings.OPENAI_REASONING_EFFORT_COACH,
                max_concurrency=settings.AI_MAX_CONCURRENCY,
                timeout=settings.AI_TIMEOUT_SECONDS,
            )
        return _DEFAULT_PROVIDER
