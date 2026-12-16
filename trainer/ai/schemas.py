from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from trainer.config import ALLOWED_TOPICS_SET


def _clean_allowed_topics(value: list[str]) -> list[str]:
    return sorted(
        {
            " ".join(str(tag).strip().lower().split())
            for tag in value
            if " ".join(str(tag).strip().lower().split()) in ALLOWED_TOPICS_SET
        }
    )


class HintsSchema(BaseModel):
    hints: list[str] = Field(
        description="Exactly 2 progressive hints: [0]=direction/observation nudge, [1]=core structural clue."
    )

    @field_validator("hints")
    @classmethod
    def _exactly_two_hints(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if len(cleaned) != 2:
            raise ValueError("hints must contain exactly 2 non-empty strings.")
        return cleaned


class TakeawaySchema(BaseModel):
    topics: list[str] = Field(
        description="1 to 3 official Codeforces topic tags from the allowed list."
    )
    takeaway: str = Field(
        description=(
            "3-5 concise sentences giving a complete conceptual algorithmic walkthrough: "
            "key observation, step-by-step algorithm, important edge cases, and time/space complexity (no C++ code)."
        )
    )

    @field_validator("takeaway")
    @classmethod
    def _non_empty_takeaway(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("takeaway must not be empty.")
        return cleaned

    @field_validator("topics")
    @classmethod
    def _allowed_topics_only(cls, value: list[str]) -> list[str]:
        cleaned = _clean_allowed_topics(value)
        if not cleaned:
            raise ValueError("topics must contain at least 1 allowed Codeforces tag.")
        return cleaned[:3]


class CoachReplySchema(BaseModel):
    verification_trace: str = Field(
        default="",
        description=(
            "Internal judge scratchpad generated BEFORE deciding status: "
            "(1) Trace the player's exact algorithm on a tricky input to check correctness; "
            "(2) Compute explicit worst-case C++ operation count vs ~10^8 ops/sec (note whether multi-test-case). "
            "If correct and worst-case ops <= 10^8 * time_limit_sec (even if sub-optimal), conclude 'VALID'."
        ),
    )
    status: Literal["solved", "partial", "incorrect"] = Field(
        description="MUST be 'solved' whenever verification_trace finds no concrete failing test case or TLE/MLE."
    )
    missed_aspect: Literal["none", "complexity", "edge_case", "logic", "incomplete"]
    feedback: str = Field(
        description="1-2 concise peer-level sentences shown to the player (never expose scratchpad fluff)."
    )

    @field_validator("feedback")
    @classmethod
    def _feedback_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("feedback must not be empty.")
        return cleaned


class CoachReplyWithTakeawaySchema(CoachReplySchema):
    takeaway: str = Field(
        default="",
        description=(
            "ONLY when status == 'solved' OR this is the final attempt (Attempt 3): "
            "3-5 concise sentences giving a complete conceptual algorithmic walkthrough "
            "(key observation, step-by-step algorithm, important edge cases, and time/space complexity; no C++ code). "
            "Otherwise return an empty string ''."
        ),
    )
    topics: list[str] = Field(
        default_factory=list,
        description=(
            "ONLY when status == 'solved' OR this is the final attempt (Attempt 3): "
            "1 to 3 official Codeforces topic tags from the allowed list. Otherwise return []."
        ),
    )

    @field_validator("takeaway")
    @classmethod
    def _strip_takeaway(cls, value: str) -> str:
        return value.strip()

    @field_validator("topics")
    @classmethod
    def _normalize_optional_topics(cls, value: list[str]) -> list[str]:
        return _clean_allowed_topics(value)[:3]

    @model_validator(mode="after")
    def _require_takeaway_when_solved(self) -> CoachReplyWithTakeawaySchema:
        if self.status == "solved" and not self.takeaway:
            raise ValueError("takeaway must not be empty when status is 'solved'.")
        return self
