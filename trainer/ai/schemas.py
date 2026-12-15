from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from trainer.config import ALLOWED_TOPICS_SET


class PuzzleRubricSchema(BaseModel):
    core_insight: str = Field(description="The core algorithmic observation or approach required.")
    required_complexity: str = Field(
        description="Slowest asymptotic complexity that passes the real C++ time limit (~10^8 ops/sec)."
    )
    common_mistakes: list[str] = Field(
        default_factory=list,
        description="Common misconceptions, off-by-ones, or TLE traps.",
    )
    valid_alternatives: list[str] = Field(
        default_factory=list,
        description="Other algorithmically valid passing approaches (including slower ones that still AC).",
    )

    @field_validator("core_insight", "required_complexity")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be empty.")
        return cleaned


class GeneratedPuzzleSchema(BaseModel):
    brief: str = Field(
        description=(
            "2-4 concise plain-text sentences keeping concrete problem premise, constraints, time limit, "
            "and multi-test-case / sum-of-N bounds ONLY if present. Never prescribe a Big-O complexity."
        )
    )
    io_format: str = Field(
        default="",
        description=(
            "1-2 crisp plain-text lines explaining what each line of the official sample Input and Output represents "
            "(e.g., 'Input: n, then n integers s_1..s_n.\\nOutput: minimum taxis needed.')."
        ),
    )
    topics: list[str] = Field(
        description="1 to 3 official Codeforces topic tags from the allowed list."
    )
    hints: list[str] = Field(
        description="Exactly 2 progressive hints: [0]=direction/observation nudge, [1]=core structural clue."
    )
    takeaway: str = Field(
        description=(
            "3-5 concise plain-text sentences giving a complete conceptual algorithmic walkthrough: "
            "key observation, step-by-step algorithm, important edge cases, and time/space complexity (no C++ code)."
        )
    )
    rubric: PuzzleRubricSchema

    @field_validator("brief", "takeaway")
    @classmethod
    def _non_empty_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Text field must not be empty.")
        return cleaned

    @field_validator("io_format")
    @classmethod
    def _clean_io_format(cls, value: str) -> str:
        return (value or "").strip()

    @field_validator("hints")
    @classmethod
    def _exactly_two_hints(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip() for item in value if isinstance(item, str) and item.strip()]
        if len(cleaned) != 2:
            raise ValueError("hints must contain exactly 2 non-empty strings.")
        return cleaned

    @field_validator("topics")
    @classmethod
    def _allowed_topics_only(cls, value: list[str]) -> list[str]:
        cleaned = sorted(
            {
                " ".join(str(tag).strip().lower().split())
                for tag in value
                if " ".join(str(tag).strip().lower().split()) in ALLOWED_TOPICS_SET
            }
        )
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
