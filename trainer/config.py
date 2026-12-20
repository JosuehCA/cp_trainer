from __future__ import annotations

CURRENT_PROMPT_VERSION = "v4"

DEFAULT_OPENAI_MODEL = "gpt-5.6-terra"
DEFAULT_REASONING_EFFORT_LAZY = "low"
DEFAULT_REASONING_EFFORT_COACH = "medium"
DEFAULT_HINT_COUNT = 2

ALLOWED_TOPICS: tuple[str, ...] = (
    "2-sat",
    "binary search",
    "bitmasks",
    "brute force",
    "chinese remainder theorem",
    "combinatorics",
    "communication",
    "constructive algorithms",
    "data structures",
    "dfs and similar",
    "divide and conquer",
    "dp",
    "dsu",
    "expression parsing",
    "fft",
    "flows",
    "games",
    "geometry",
    "graph matchings",
    "graphs",
    "greedy",
    "hashing",
    "implementation",
    "math",
    "matrices",
    "meet-in-the-middle",
    "number theory",
    "probabilities",
    "schedules",
    "shortest paths",
    "sortings",
    "string suffix structures",
    "strings",
    "ternary search",
    "trees",
    "two pointers",
)

ALLOWED_TOPICS_SET: frozenset[str] = frozenset(ALLOWED_TOPICS)

DIFFICULTY_BANDS: dict[str, tuple[int, int]] = {
    "warmup": (800, 1100),
    "club_core": (1100, 1500),
    "contest_solid": (1500, 1900),
    "hard": (1900, 2300),
}

RATED_WINDOW_PRIMARY_BELOW = 50
RATED_WINDOW_PRIMARY_ABOVE = 150
RATED_WINDOW_FALLBACK_BELOW = 100
RATED_WINDOW_FALLBACK_ABOVE = 300

MAX_ATTEMPTS = 3
ELO_K_FACTOR = 32
DEFAULT_RATING = 800
MIN_PACK_SIZE = 2
MAX_PACK_SIZE = 8
DEFAULT_PACK_SIZE = 4

ATCODER_COLOR_THRESHOLDS: tuple[tuple[int, str], ...] = (
    (400, "Grey"),
    (800, "Brown"),
    (1200, "Green"),
    (1600, "Cyan"),
    (2000, "Blue"),
    (2400, "Yellow"),
    (2800, "Orange"),
)


def atcoder_color_label(raw_difficulty: int | None) -> str:
    if raw_difficulty is None:
        return "Unrated"
    for cutoff, label in ATCODER_COLOR_THRESHOLDS:
        if raw_difficulty < cutoff:
            return label
    return "Red"
