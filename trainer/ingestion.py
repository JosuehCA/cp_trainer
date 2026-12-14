from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

import httpx

from trainer.models import SourceProblem
from trainer.problem_bank import (
    is_text_only_problem,
    normalize_atcoder_difficulty,
    normalize_topics,
)

HF_ROWS_API = "https://datasets-server.huggingface.co/rows"
KENKOOOO_PROBLEMS_URL = "https://kenkoooo.com/atcoder/resources/problems.json"
KENKOOOO_MODELS_URL = "https://kenkoooo.com/atcoder/resources/problem-models.json"

_ATCODER_TASK_RE = re.compile(r"\b([a-z0-9]+_[a-z0-9_]+)\b", re.IGNORECASE)
_JAPANESE_CHAR_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
_ASCII_LETTER_RE = re.compile(r"[A-Za-z]")
_CPP_LANGUAGE_VALUES = {2, "2", "cpp", "c++", "cpp17", "cpp20", "gnu c++"}


def map_cf_tags(raw_tags: list[str] | None) -> list[str]:
    return normalize_topics(raw_tags)


def _is_english_statement(text: str) -> bool:
    if not text or not text.strip():
        return False
    jp_count = len(_JAPANESE_CHAR_RE.findall(text))
    ascii_count = len(_ASCII_LETTER_RE.findall(text))
    if ascii_count < 20:
        return False
    return jp_count <= ascii_count * 0.1


def parse_open_r1_cf_row(row: dict[str, Any]) -> dict[str, Any] | None:
    contest_id = str(row.get("contest_id") or "").strip()
    index = str(row.get("index") or "").strip()
    title = str(row.get("title") or "").strip()
    description = str(row.get("description") or "").strip()
    editorial = str(row.get("editorial") or "").strip()
    raw_rating = row.get("rating")
    raw_tags = row.get("tags") or []

    if not (contest_id and index and title and description and editorial):
        return None
    if raw_rating is None:
        return None
    try:
        rating = int(str(raw_rating).strip())
    except (TypeError, ValueError):
        return None
    if rating < 800:
        return None
    if not is_text_only_problem(description, raw_tags):
        return None

    constraint_parts: list[str] = []
    if row.get("input_format"):
        constraint_parts.append(str(row["input_format"]).strip())
    if row.get("time_limit") is not None:
        constraint_parts.append(f"Time limit: {row['time_limit']}s")
    if row.get("memory_limit") is not None:
        constraint_parts.append(f"Memory limit: {row['memory_limit']}MB")

    return {
        "external_id": f"cf:{contest_id}{index}",
        "platform": SourceProblem.Platform.CODEFORCES,
        "title": title[:255],
        "url": f"https://codeforces.com/problemset/problem/{contest_id}/{index}",
        "statement": description,
        "constraints_text": "\n".join(constraint_parts),
        "reference_solution": f"Editorial:\n{editorial}",
        "raw_difficulty": rating,
        "normalized_difficulty": rating,
        "topics": map_cf_tags(raw_tags),
        "is_eligible": True,
    }


def _extract_atcoder_task_id(
    row: dict[str, Any], kenkoooo_problems: dict[str, dict[str, Any]]
) -> str | None:
    for candidate_key in ("task_id", "problem_id", "id", "name"):
        val = str(row.get(candidate_key) or "").strip()
        if not val:
            continue
        lowered = val.lower()
        if lowered in kenkoooo_problems:
            return lowered
        match = _ATCODER_TASK_RE.search(lowered)
        if match and match.group(1) in kenkoooo_problems:
            return match.group(1)
    return None


def _extract_cpp_solution(solutions: Any) -> str | None:
    if not isinstance(solutions, dict):
        return None
    languages = solutions.get("language") or []
    codes = solutions.get("solution") or []
    cpp_codes: list[str] = []
    for lang, code in zip(languages, codes):
        lang_norm = lang.strip().lower() if isinstance(lang, str) else lang
        if lang_norm in _CPP_LANGUAGE_VALUES and isinstance(code, str) and code.strip():
            cpp_codes.append(code.strip())
    if not cpp_codes:
        return None
    # Prefer the most concise clean C++ solution to keep AI prompt context lean
    cpp_codes.sort(key=len)
    return cpp_codes[0][:6000]


def parse_atcoder_code_contests_row(
    row: dict[str, Any],
    kenkoooo_models: dict[str, dict[str, Any]],
    kenkoooo_problems: dict[str, dict[str, Any]],
) -> dict[str, Any] | None:
    source = row.get("source")
    # deepmind/code_contests Source enum: 1=CODECHEF, 2=CODEFORCES, 5=ATCODER
    if source not in (5, "5", "ATCODER", "atcoder", "AtCoder"):
        return None

    description = str(row.get("description") or "").strip()
    if not _is_english_statement(description):
        return None
    if not is_text_only_problem(description, []):
        return None

    task_id = _extract_atcoder_task_id(row, kenkoooo_problems)
    if not task_id:
        return None

    model_info = kenkoooo_models.get(task_id) or {}
    raw_diff = model_info.get("difficulty")
    if raw_diff is None:
        return None
    try:
        raw_difficulty = int(round(float(raw_diff)))
    except (TypeError, ValueError):
        return None

    cpp_code = _extract_cpp_solution(row.get("solutions"))
    if not cpp_code:
        return None

    problem_meta = kenkoooo_problems[task_id]
    contest_id = str(problem_meta.get("contest_id") or "").strip()
    title = str(problem_meta.get("title") or row.get("name") or task_id).strip()
    if not contest_id:
        return None

    return {
        "external_id": f"ac:{task_id}",
        "platform": SourceProblem.Platform.ATCODER,
        "title": title[:255],
        "url": f"https://atcoder.jp/contests/{contest_id}/tasks/{task_id}",
        "statement": description,
        "constraints_text": "",
        "reference_solution": f"C++ AC solution:\n{cpp_code}",
        "raw_difficulty": raw_difficulty,
        "normalized_difficulty": normalize_atcoder_difficulty(raw_difficulty),
        "topics": [],
        "is_eligible": True,
    }


def upsert_source_problems(records: Iterable[dict[str, Any]]) -> tuple[int, int]:
    created_count = 0
    updated_count = 0
    for record in records:
        external_id = record["external_id"]
        existing = SourceProblem.objects.filter(external_id=external_id).first()
        if existing is None:
            SourceProblem.objects.create(**record)
            created_count += 1
            continue

        # Preserve lazily backfilled or offline-imported topics if incoming topics are empty
        incoming_topics = record.get("topics") or []
        preserved_topics = incoming_topics if incoming_topics else (existing.topics or [])
        for field_name in (
            "platform",
            "title",
            "url",
            "statement",
            "constraints_text",
            "reference_solution",
            "raw_difficulty",
            "normalized_difficulty",
            "is_eligible",
        ):
            setattr(existing, field_name, record[field_name])
        existing.topics = preserved_topics
        existing.save()
        updated_count += 1
    return created_count, updated_count


def iter_jsonl_file(path: Path) -> Iterator[dict[str, Any]]:
    with path.open("r", encoding="utf-8") as handle:
        for line in handle:
            stripped = line.strip()
            if stripped:
                yield json.loads(stripped)


def iter_hf_dataset_rows(
    dataset: str,
    *,
    config: str = "default",
    split: str = "train",
    limit: int = 500,
    page_size: int = 100,
    timeout: float = 30.0,
) -> Iterator[dict[str, Any]]:
    fetched = 0
    offset = 0
    with httpx.Client(timeout=timeout) as client:
        while fetched < limit:
            batch = min(page_size, limit - fetched)
            response = client.get(
                HF_ROWS_API,
                params={
                    "dataset": dataset,
                    "config": config,
                    "split": split,
                    "offset": offset,
                    "length": batch,
                },
            )
            response.raise_for_status()
            rows = response.json().get("rows") or []
            if not rows:
                break
            for item in rows:
                yield item.get("row", item)
                fetched += 1
                if fetched >= limit:
                    break
            offset += len(rows)


def fetch_kenkoooo_metadata(
    *, timeout: float = 30.0
) -> tuple[dict[str, dict[str, Any]], dict[str, dict[str, Any]]]:
    with httpx.Client(timeout=timeout) as client:
        problems_resp = client.get(KENKOOOO_PROBLEMS_URL)
        problems_resp.raise_for_status()
        models_resp = client.get(KENKOOOO_MODELS_URL)
        models_resp.raise_for_status()
    problems_by_id = {
        str(p["id"]).lower(): p for p in problems_resp.json() if isinstance(p, dict) and p.get("id")
    }
    models_by_id = {
        str(k).lower(): v for k, v in models_resp.json().items() if isinstance(v, dict)
    }
    return models_by_id, problems_by_id
