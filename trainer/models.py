from __future__ import annotations

import math
import secrets
import string

from django.conf import settings
from django.db import models

from trainer.config import atcoder_color_label

SHORT_ID_ALPHABET = string.ascii_lowercase + string.digits
SHORT_ID_LENGTH = 8


def generate_short_id() -> str:
    return "".join(secrets.choice(SHORT_ID_ALPHABET) for _ in range(SHORT_ID_LENGTH))


class SourceProblem(models.Model):
    class Platform(models.TextChoices):
        CODEFORCES = "codeforces", "Codeforces"
        ATCODER = "atcoder", "AtCoder"

    external_id = models.CharField(max_length=64, unique=True)
    platform = models.CharField(max_length=16, choices=Platform.choices, db_index=True)
    title = models.CharField(max_length=255)
    url = models.URLField(max_length=500)
    statement = models.TextField()
    constraints_text = models.TextField(blank=True, default="")
    sample_tests = models.JSONField(default=list, blank=True)
    sample_note = models.TextField(blank=True, default="")
    reference_solution = models.TextField()
    raw_difficulty = models.IntegerField(null=True, blank=True, db_index=True)
    normalized_difficulty = models.IntegerField(db_index=True)
    topics = models.JSONField(default=list, blank=True)
    is_eligible = models.BooleanField(default=True, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["is_eligible", "platform", "normalized_difficulty"]),
            models.Index(fields=["is_eligible", "platform", "raw_difficulty"]),
        ]

    @property
    def platform_badge(self) -> str:
        if self.platform == self.Platform.CODEFORCES:
            rating = self.raw_difficulty if self.raw_difficulty is not None else self.normalized_difficulty
            return f"CF {rating}"
        if self.raw_difficulty is not None:
            display = (
                round(400 * math.exp((self.raw_difficulty - 400) / 400))
                if self.raw_difficulty < 400
                else self.raw_difficulty
            )
            return f"AtCoder {display} ({atcoder_color_label(display)})"
        return f"AtCoder ~{self.normalized_difficulty}"

    def __str__(self) -> str:
        return f"{self.external_id} — {self.title}"


class Puzzle(models.Model):
    id = models.CharField(
        primary_key=True,
        max_length=16,
        default=generate_short_id,
        editable=False,
    )
    source_problem = models.ForeignKey(
        SourceProblem,
        on_delete=models.CASCADE,
        related_name="puzzles",
    )
    prompt_version = models.CharField(max_length=32, db_index=True)
    brief = models.TextField()
    io_format = models.TextField(blank=True, default="")
    focus_prompt = models.CharField(max_length=400, blank=True, default="")
    cpp_snippet = models.TextField(blank=True, default="")
    completed_cpp = models.TextField(blank=True, default="")
    hints = models.JSONField(default=list, blank=True)
    takeaway = models.TextField(blank=True, default="")
    rubric = models.JSONField(default=dict, blank=True)
    topics = models.JSONField(default=list, blank=True)
    is_flagged = models.BooleanField(default=False, db_index=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        indexes = [
            models.Index(fields=["source_problem", "prompt_version", "is_flagged"]),
        ]

    def __str__(self) -> str:
        return f"Puzzle {self.id} ({self.source_problem.external_id})"


class Pack(models.Model):
    code = models.CharField(
        primary_key=True,
        max_length=16,
        default=generate_short_id,
        editable=False,
    )
    title = models.CharField(max_length=120)
    blind_mode = models.BooleanField(default=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="created_packs",
    )
    puzzles = models.ManyToManyField(Puzzle, through="PackPuzzle", related_name="packs")
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self) -> str:
        return f"Pack {self.code}: {self.title}"


class PackPuzzle(models.Model):
    pack = models.ForeignKey(Pack, on_delete=models.CASCADE, related_name="pack_puzzles")
    puzzle = models.ForeignKey(Puzzle, on_delete=models.CASCADE)
    position = models.PositiveSmallIntegerField()

    class Meta:
        ordering = ["position"]
        constraints = [
            models.UniqueConstraint(fields=["pack", "position"], name="unique_pack_position"),
            models.UniqueConstraint(fields=["pack", "puzzle"], name="unique_pack_puzzle"),
        ]


class PuzzleReport(models.Model):
    class Reason(models.TextChoices):
        BAD_STATEMENT = "bad_statement", "Unclear or broken problem brief"
        WRONG_SOLUTION = "wrong_solution", "Wrong solution or grading"
        UNCLEAR_GAP = "unclear_gap", "Unclear missing step"

    puzzle = models.ForeignKey(Puzzle, on_delete=models.CASCADE, related_name="reports")
    reason = models.CharField(max_length=32, choices=Reason.choices)
    created_at = models.DateTimeField(auto_now_add=True)


class DailyAIUsage(models.Model):
    date = models.DateField(primary_key=True)
    generation_calls = models.PositiveIntegerField(default=0)
    coaching_calls = models.PositiveIntegerField(default=0)

    @property
    def total_calls(self) -> int:
        return self.generation_calls + self.coaching_calls


class UserPuzzleProgress(models.Model):
    class Outcome(models.TextChoices):
        SOLVED = "solved", "Solved"
        FAILED = "failed", "Failed"
        REVEALED = "revealed", "Revealed"

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="puzzle_progress",
    )
    puzzle = models.ForeignKey(
        Puzzle,
        on_delete=models.CASCADE,
        related_name="user_progress",
    )
    outcome_kind = models.CharField(max_length=16, choices=Outcome.choices)
    attempt_number = models.PositiveSmallIntegerField(default=0)
    hints_used = models.PositiveSmallIntegerField(default=0)
    is_rated = models.BooleanField(default=False)
    elo_delta = models.SmallIntegerField(default=0)
    reported = models.BooleanField(default=False)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "puzzle"],
                name="unique_user_puzzle_progress",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "-updated_at"]),
        ]

    def __str__(self) -> str:
        return f"Progress(user={self.user_id}, puzzle={self.puzzle_id}, {self.outcome_kind})"
