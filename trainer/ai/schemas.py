from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field, field_validator

from trainer.config import ALLOWED_TOPICS_SET

TODO_MARKER = "// TODO - CODE HERE"


class PuzzleRubricSchema(BaseModel):
    core_insight: str = Field(description="The core algorithmic observation or transition required.")
    required_complexity: str = Field(description="Target time/space complexity required by constraints.")
    common_mistakes: list[str] = Field(
        default_factory=list,
        description="Common misconceptions, off-by-ones, or TLE traps.",
    )
    valid_alternatives: list[str] = Field(
        default_factory=list,
        description="Other algorithmically valid approaches that also satisfy the constraints.",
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
        description="2-4 concise sentences keeping concrete problem premise, constraints, and multi-test-case bounds ONLY if present."
    )
    focus_prompt: str = Field(
        default="",
        description="Leave empty string ''; do not include an upfront guiding question.",
    )
    topics: list[str] = Field(
        description="1 to 3 official Codeforces topic tags from the allowed list."
    )
    cpp_snippet: str = Field(
        description="10-25 line C++ skeleton containing exactly one '// TODO - CODE HERE' gap."
    )
    completed_cpp: str = Field(
        description="Complete C++ snippet with the missing step filled in (no TODO marker)."
    )
    hints: list[str] = Field(
        description="Exactly 2 progressive hints: [0]=direction/technique nudge, [1]=structural clue."
    )
    takeaway: str = Field(
        description="2-4 concise sentences explaining why the missing step works and its complexity."
    )
    rubric: PuzzleRubricSchema

    @field_validator("brief", "takeaway")
    @classmethod
    def _non_empty_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Text field must not be empty.")
        return cleaned

    @field_validator("cpp_snippet")
    @classmethod
    def _must_contain_todo_marker(cls, value: str) -> str:
        if TODO_MARKER not in value:
            raise ValueError(f"cpp_snippet must contain exact marker '{TODO_MARKER}'.")
        return value.strip("\n")

    @field_validator("completed_cpp")
    @classmethod
    def _must_not_contain_todo_marker(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("completed_cpp must not be empty.")
        if TODO_MARKER in value:
            raise ValueError(f"completed_cpp must not contain '{TODO_MARKER}'.")
        return value.strip("\n")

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
