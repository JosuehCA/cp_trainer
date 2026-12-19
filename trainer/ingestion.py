from __future__ import annotations

import gzip
import html as html_lib
import json
import re
import struct
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx

from trainer.models import SourceProblem
from trainer.problem_bank import (
    is_text_only_problem,
    normalize_atcoder_difficulty,
    normalize_topics,
)
from trainer.statement_formatter import is_allowed_image_url, is_picture_only_note

HF_ROWS_API = "https://datasets-server.huggingface.co/rows"
HF_PARQUET_API = "https://datasets-server.huggingface.co/parquet"
KENKOOOO_PROBLEMS_URL = "https://kenkoooo.com/atcoder/resources/problems.json"
KENKOOOO_MODELS_URL = "https://kenkoooo.com/atcoder/resources/problem-models.json"
MMCODE_ZIP_URL = "https://huggingface.co/datasets/likaixin/MMCode/resolve/main/mmcode_original_files.zip"

CF_PARQUET_COLUMNS = (
    "contest_id",
    "index",
    "title",
    "description",
    "input_format",
    "output_format",
    "time_limit",
    "memory_limit",
    "examples",
    "note",
    "editorial",
    "rating",
    "tags",
)
ATCODER_PARQUET_COLUMNS = ("source", "name", "description", "public_tests", "solutions")
CODE_CONTESTS_CF_COLUMNS = ("source", "name", "description")

MAX_STORED_SAMPLES = 4
MAX_SAMPLE_CHARS = 2000
MAX_SAMPLE_NOTE_CHARS = 4500

_CODE_CONTESTS_CF_NAME_RE = re.compile(r"^(\d+)_([A-Za-z0-9]+)\.")
_CODE_CONTESTS_NOTE_RE = re.compile(r"(?:^|\n)Note[ \t]*\n+(.*)\Z", re.DOTALL)
_CODE_CONTESTS_INPUT_HEAD_RE = re.compile(r"(?:^|\n)Input[ \t]*\n+")
_BROKEN_DOUBLE_LIST_RE = re.compile(r"(?:^|\n)- [^\n]+\n\n- ")
_HTML_IMG_TAG_RE = re.compile(r"<img\b[^>]*>", re.IGNORECASE)
_HTML_IMG_SRC_RE = re.compile(r'src=["\']([^"\']+)["\']', re.IGNORECASE)
_MMCODE_MD_IMG_RE = re.compile(r"!\[([^\]]*)\]\(([^)\s]+)\)")
_MMCODE_NUM_FILE_RE = re.compile(r"/(\d+)\.[^/]+$")
_MMCODE_CF_PID_RE = re.compile(r"^cf_(\d+)_([A-Za-z0-9]+)$", re.IGNORECASE)
_MMCODE_AC_PID_RE = re.compile(r"^ac_([a-z0-9_]+)$", re.IGNORECASE)
_MMCODE_CF_URL_RE = re.compile(
    r"codeforces\.com/(?:problemset/problem|contest)/(\d+)/(?:problem/)?([A-Za-z0-9]+)",
    re.IGNORECASE,
)
_MMCODE_AC_URL_RE = re.compile(r"atcoder\.jp/contests/[^/]+/tasks/([a-z0-9_]+)", re.IGNORECASE)
_MMCODE_ZIP_CF_ENTRY_RE = re.compile(
    r"(?:^|/)cf_(\d+)_([A-Za-z0-9]+)/data\.json$", re.IGNORECASE
)
_MMCODE_ZIP_AC_ENTRY_RE = re.compile(r"(?:^|/)ac_([a-z0-9_]+)/data\.json$", re.IGNORECASE)
_UNRECOVERED_IMG_TAG_RE = re.compile(r"<image\s*/?>", re.IGNORECASE)

_ATCODER_TASK_RE = re.compile(r"\b([a-z0-9]+_[a-z0-9_]+)\b", re.IGNORECASE)
_CODE_CONTESTS_PREFIX_RE = re.compile(r"^p\d+\s+", re.IGNORECASE)
_STANDARD_ATCODER_CONTEST_RE = re.compile(
    r"^atcoder\s+(beginner|regular|grand)\s+contest\s+(\d+)$", re.IGNORECASE
)
_TITLE_INDEX_PREFIX_RE = re.compile(r"^[a-z0-9]+\.\s*", re.IGNORECASE)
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


def _normalize_sample_block(text: Any) -> str:
    if text is None:
        return ""
    lines = str(text).replace("\r\n", "\n").replace("\r", "\n").split("\n")
    cleaned = "\n".join(line.rstrip() for line in lines).strip("\n")
    if len(cleaned) > MAX_SAMPLE_CHARS:
        cleaned = cleaned[:MAX_SAMPLE_CHARS].rstrip() + "\n..."
    return cleaned


def clean_sample_note(raw_note: Any) -> str:
    """Normalize Codeforces/code_contests sample note while preserving $$$ math for KaTeX."""
    if not raw_note:
        return ""
    text = str(raw_note).replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ").strip()
    if not text:
        return ""
    lines = [line.rstrip() for line in text.split("\n")]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    if is_picture_only_note(text):
        return ""
    if len(text) > MAX_SAMPLE_NOTE_CHARS:
        cut = text[:MAX_SAMPLE_NOTE_CHARS]
        # Avoid slicing in the middle of an inline ![diagram](https://...) token
        last_img_open = cut.rfind("![")
        if last_img_open != -1 and ")" not in cut[last_img_open:]:
            cut = cut[:last_img_open]
        text = cut.rstrip() + "..."
    return text


def parse_code_contests_cf_patch(row: dict[str, Any]) -> dict[str, str] | None:
    """Extract uncorrupted Codeforces Note & statement body from deepmind/code_contests (source=2)."""
    source = row.get("source")
    if source not in (2, "2", "CODEFORCES", "codeforces", "Codeforces"):
        return None
    name = str(row.get("name") or "").strip()
    match = _CODE_CONTESTS_CF_NAME_RE.match(name)
    if not match:
        return None
    description = str(row.get("description") or "").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not description:
        return None

    external_id = f"cf:{match.group(1)}{match.group(2).upper()}"
    note_match = _CODE_CONTESTS_NOTE_RE.search(description)
    sample_note = clean_sample_note(note_match.group(1)) if note_match else ""

    input_match = _CODE_CONTESTS_INPUT_HEAD_RE.search(description)
    statement_body = description[: input_match.start()].strip() if input_match else ""

    if not sample_note and not statement_body:
        return None
    return {
        "external_id": external_id,
        "sample_note": sample_note,
        "statement": statement_body,
    }


def backfill_cf_from_code_contests(rows: Iterable[dict[str, Any]]) -> tuple[int, int]:
    """Repair open-r1/codeforces scraped notes & broken double-list statements using deepmind/code_contests."""
    existing_by_id = {
        sp.external_id: sp
        for sp in SourceProblem.objects.filter(platform=SourceProblem.Platform.CODEFORCES).only(
            "id", "external_id", "statement", "sample_note"
        )
    }
    notes_updated = 0
    statements_repaired = 0

    for row in rows:
        patch = parse_code_contests_cf_patch(row)
        if patch is None:
            continue
        sp = existing_by_id.get(patch["external_id"])
        if sp is None:
            continue

        update_fields: list[str] = []
        if patch["sample_note"] and patch["sample_note"] != sp.sample_note:
            sp.sample_note = patch["sample_note"]
            update_fields.append("sample_note")
            notes_updated += 1
        if (
            patch["statement"]
            and _BROKEN_DOUBLE_LIST_RE.search(sp.statement or "")
            and not _BROKEN_DOUBLE_LIST_RE.search(patch["statement"])
        ):
            sp.statement = patch["statement"]
            update_fields.append("statement")
            statements_repaired += 1

        if update_fields:
            sp.save(update_fields=update_fields)

    return notes_updated, statements_repaired


def _extract_cf_examples(raw_examples: Any) -> list[dict[str, str]]:
    if not raw_examples:
        return []
    samples: list[dict[str, str]] = []
    if isinstance(raw_examples, dict):
        inputs = raw_examples.get("input") or []
        outputs = raw_examples.get("output") or []
        pairs = zip(inputs, outputs)
        for inp, out in pairs:
            c_in = _normalize_sample_block(inp)
            c_out = _normalize_sample_block(out)
            if c_in or c_out:
                samples.append({"input": c_in, "output": c_out})
                if len(samples) >= MAX_STORED_SAMPLES:
                    break
        return samples

    if isinstance(raw_examples, (list, tuple)):
        for item in raw_examples:
            if not isinstance(item, dict):
                continue
            c_in = _normalize_sample_block(item.get("input"))
            c_out = _normalize_sample_block(item.get("output"))
            if c_in or c_out:
                samples.append({"input": c_in, "output": c_out})
                if len(samples) >= MAX_STORED_SAMPLES:
                    break
    return samples


_ATCODER_EXAMPLES_PAIR_RE = re.compile(
    r"(?:^|\n)(?:Sample[ \t]+)?Input(?:[ \t]*\d+)?[ \t]*\n+(.*?)\n+(?:Sample[ \t]+)?Output(?:[ \t]*\d+)?[ \t]*\n+(.*?)(?=\n+(?:Sample[ \t]+)?Input(?:[ \t]*\d+)?[ \t]*\n|\Z)",
    re.IGNORECASE | re.DOTALL,
)


def _extract_atcoder_samples(raw_public_tests: Any, description: str) -> list[dict[str, str]]:
    samples = _extract_cf_examples(raw_public_tests)
    if samples:
        return samples
    # Fallback: parse Examples section from AtCoder description text
    marker_idx = description.lower().rfind("examples")
    search_text = description[marker_idx:] if marker_idx != -1 else description
    for match in _ATCODER_EXAMPLES_PAIR_RE.finditer(search_text):
        c_in = _normalize_sample_block(match.group(1))
        c_out = _normalize_sample_block(match.group(2))
        if c_in and c_out:
            samples.append({"input": c_in, "output": c_out})
            if len(samples) >= MAX_STORED_SAMPLES:
                break
    return samples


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
    if row.get("output_format"):
        constraint_parts.append(f"Output format:\n{str(row['output_format']).strip()}")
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
        "sample_tests": _extract_cf_examples(row.get("examples")),
        "sample_note": clean_sample_note(row.get("note")),
        "reference_solution": f"Editorial:\n{editorial}",
        "raw_difficulty": rating,
        "normalized_difficulty": rating,
        "topics": map_cf_tags(raw_tags),
        "is_eligible": True,
    }


def _normalize_title_key(text: str) -> str:
    stripped = _TITLE_INDEX_PREFIX_RE.sub("", text.strip())
    return " ".join(stripped.lower().split())


def _derive_standard_contest_id(contest_title: str) -> str | None:
    match = _STANDARD_ATCODER_CONTEST_RE.match(" ".join(contest_title.strip().split()))
    if not match:
        return None
    kind = match.group(1).lower()
    num = int(match.group(2))
    prefix = {"beginner": "abc", "regular": "arc", "grand": "agc"}[kind]
    return f"{prefix}{num:03d}"


def _build_kenkoooo_title_indexes(
    kenkoooo_problems: dict[str, dict[str, Any]],
) -> tuple[dict[tuple[str, str], str], dict[str, str | None]]:
    by_contest_and_name: dict[tuple[str, str], str] = {}
    by_unique_name: dict[str, str | None] = {}
    for task_id, meta in kenkoooo_problems.items():
        contest_id = str(meta.get("contest_id") or "").strip().lower()
        raw_name = str(meta.get("name") or meta.get("title") or "").strip()
        if not raw_name:
            continue
        name_key = _normalize_title_key(raw_name)
        if not name_key:
            continue
        if contest_id:
            by_contest_and_name[(contest_id, name_key)] = task_id
        if name_key in by_unique_name:
            by_unique_name[name_key] = None  # Ambiguous across contests
        else:
            by_unique_name[name_key] = task_id
    return by_contest_and_name, by_unique_name


def _extract_atcoder_task_id(
    row: dict[str, Any],
    kenkoooo_problems: dict[str, dict[str, Any]],
    *,
    title_indexes: tuple[dict[tuple[str, str], str], dict[str, str | None]] | None = None,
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

    # Handle deepmind/code_contests format: "p02613 AtCoder Beginner Contest 173 - Judge Status Summary"
    raw_name = str(row.get("name") or "").strip()
    if not raw_name:
        return None
    cleaned = _CODE_CONTESTS_PREFIX_RE.sub("", raw_name).strip()
    if " - " not in cleaned:
        return None
    contest_title, problem_title = cleaned.split(" - ", 1)
    name_key = _normalize_title_key(problem_title)
    if not name_key:
        return None

    by_contest_and_name, by_unique_name = (
        title_indexes if title_indexes is not None else _build_kenkoooo_title_indexes(kenkoooo_problems)
    )
    derived_contest = _derive_standard_contest_id(contest_title)
    if derived_contest and (derived_contest, name_key) in by_contest_and_name:
        return by_contest_and_name[(derived_contest, name_key)]
    return by_unique_name.get(name_key)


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
    *,
    title_indexes: tuple[dict[tuple[str, str], str], dict[str, str | None]] | None = None,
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

    task_id = _extract_atcoder_task_id(row, kenkoooo_problems, title_indexes=title_indexes)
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
        "sample_tests": _extract_atcoder_samples(row.get("public_tests"), description),
        "sample_note": "",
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
        incoming_samples = record.get("sample_tests") or []
        preserved_samples = incoming_samples if incoming_samples else (existing.sample_tests or [])
        incoming_note = record.get("sample_note") or ""
        preserved_note = incoming_note if incoming_note else (existing.sample_note or "")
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
        existing.sample_tests = preserved_samples
        existing.sample_note = preserved_note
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


def fetch_hf_parquet_urls(
    dataset: str,
    *,
    config: str = "default",
    split: str = "train",
    timeout: float = 30.0,
) -> list[str]:
    with httpx.Client(timeout=timeout) as client:
        response = client.get(HF_PARQUET_API, params={"dataset": dataset})
        response.raise_for_status()
    files = response.json().get("parquet_files") or []
    return [
        str(f["url"])
        for f in files
        if f.get("config") == config and f.get("split") == split and f.get("url")
    ]


def iter_hf_parquet_rows(
    dataset: str,
    *,
    columns: Iterable[str],
    config: str = "default",
    split: str = "train",
    where_sql: str = "",
    limit: int = 500,
    parquet_urls: list[str] | None = None,
    timeout: float = 30.0,
) -> Iterator[dict[str, Any]]:
    """Stream only the requested lightweight columns from HuggingFace Parquet shards via DuckDB."""
    import duckdb

    col_list = list(columns)
    select_expr = ", ".join(f'"{c}"' for c in col_list)
    where_clause = f" WHERE {where_sql}" if where_sql.strip() else ""
    urls = (
        list(parquet_urls)
        if parquet_urls is not None
        else fetch_hf_parquet_urls(dataset, config=config, split=split, timeout=timeout)
    )

    con = duckdb.connect()
    yielded = 0
    try:
        for url in urls:
            if limit > 0 and yielded >= limit:
                break
            remaining = (limit - yielded) if limit > 0 else 0
            limit_clause = f" LIMIT {int(remaining)}" if remaining > 0 else ""
            query = f"SELECT {select_expr} FROM read_parquet(?){where_clause}{limit_clause}"
            cursor = con.execute(query, [url])
            while True:
                batch = cursor.fetchmany(200)
                if not batch:
                    break
                for row_tuple in batch:
                    yield dict(zip(col_list, row_tuple))
                    yielded += 1
                    if limit > 0 and yielded >= limit:
                        return
    finally:
        con.close()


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


def _normalize_upstream_image_url(raw_src: str, *, platform: str) -> str:
    src = html_lib.unescape(str(raw_src or "")).strip()
    if not src:
        return ""
    if src.startswith("//"):
        src = f"https:{src}"
    elif src.startswith("/"):
        if platform == SourceProblem.Platform.CODEFORCES:
            src = f"https://codeforces.com{src}"
        elif platform == SourceProblem.Platform.ATCODER:
            src = f"https://atcoder.jp{src}"
    else:
        if platform == SourceProblem.Platform.ATCODER:
            legacy_ac = re.match(
                r"^https?://[a-z0-9_-]+\.contest\.atcoder\.jp/img/(.+)$",
                src,
                re.IGNORECASE,
            )
            if legacy_ac:
                src = f"https://img.atcoder.jp/{legacy_ac.group(1)}"
        if src.startswith("http://"):
            upgraded = "https://" + src[len("http://") :]
            if is_allowed_image_url(upgraded):
                src = upgraded
    return src


def extract_mmcode_image_urls(raw_html: str, *, platform: str) -> list[str]:
    """Extract ordered diagram image URLs from an MMCode raw_problem HTML blob."""
    search_html = str(raw_html or "")
    if not search_html:
        return []
    if platform == SourceProblem.Platform.ATCODER:
        lower = search_html.lower()
        en_idx = lower.find('class="lang-en"')
        if en_idx == -1:
            en_idx = lower.find("class='lang-en'")
        if en_idx != -1:
            ja_after = lower.find('class="lang-ja"', en_idx)
            if ja_after == -1:
                ja_after = lower.find("class='lang-ja'", en_idx)
            search_html = search_html[en_idx:ja_after] if ja_after != -1 else search_html[en_idx:]

    urls: list[str] = []
    for tag in _HTML_IMG_TAG_RE.findall(search_html):
        src_match = _HTML_IMG_SRC_RE.search(tag)
        if not src_match:
            continue
        url = _normalize_upstream_image_url(src_match.group(1), platform=platform)
        if not url:
            continue
        lowered = url.lower()
        if platform == SourceProblem.Platform.ATCODER and (
            "atcoder.png" in lowered or "favicon" in lowered
        ):
            continue
        urls.append(url)
    return urls


def resolve_mmcode_markdown_images(markdown_text: str, ordered_urls: list[str]) -> str:
    """Replace MMCode local image markdown references with verified 1-based allowlisted CDN URLs."""
    if not markdown_text:
        return ""

    def _replace(match: re.Match[str]) -> str:
        ref = match.group(2).strip()
        if is_allowed_image_url(ref):
            return f"![diagram]({ref})"
        num_match = _MMCODE_NUM_FILE_RE.search(ref)
        if num_match:
            idx = int(num_match.group(1))
            if 1 <= idx <= len(ordered_urls) and is_allowed_image_url(ordered_urls[idx - 1]):
                return f"![diagram]({ordered_urls[idx - 1]})"
        return ""

    return _MMCODE_MD_IMG_RE.sub(_replace, markdown_text)


def _extract_mmcode_identity(entry: dict[str, Any]) -> tuple[str, str] | None:
    pid = str(entry.get("problem_id") or "").strip()
    url = str(entry.get("url") or "").strip()
    source = str(entry.get("source") or "").strip().lower()

    m_cf = _MMCODE_CF_PID_RE.match(pid)
    if m_cf:
        return f"cf:{m_cf.group(1)}{m_cf.group(2).upper()}", SourceProblem.Platform.CODEFORCES

    m_ac = _MMCODE_AC_PID_RE.match(pid)
    if m_ac:
        return f"ac:{m_ac.group(1).lower()}", SourceProblem.Platform.ATCODER

    m_cf_url = _MMCODE_CF_URL_RE.search(url)
    if m_cf_url:
        return (
            f"cf:{m_cf_url.group(1)}{m_cf_url.group(2).upper()}",
            SourceProblem.Platform.CODEFORCES,
        )

    m_ac_url = _MMCODE_AC_URL_RE.search(url)
    if m_ac_url:
        return f"ac:{m_ac_url.group(1).lower()}", SourceProblem.Platform.ATCODER

    cid = str(entry.get("contest_id") or "").strip()
    idx = str(entry.get("problem_index") or "").strip().upper()
    if (source == "codeforces" or cid.isdigit()) and cid and idx:
        return f"cf:{cid}{idx}", SourceProblem.Platform.CODEFORCES

    return None


def parse_mmcode_patch(entry: dict[str, Any]) -> dict[str, Any] | None:
    """Build a deterministic diagram backfill patch from a single MMCode entry."""
    identity = _extract_mmcode_identity(entry)
    if identity is None:
        return None
    external_id, platform = identity
    raw_html = str(entry.get("raw_problem") or "")
    ordered_urls = extract_mmcode_image_urls(raw_html, platform=platform)

    if platform == SourceProblem.Platform.CODEFORCES:
        raw_note = str(entry.get("note") or "").strip()
        if not raw_note:
            return None
        resolved_note = clean_sample_note(resolve_mmcode_markdown_images(raw_note, ordered_urls))
        if not any(
            is_allowed_image_url(m.group(2)) for m in _MMCODE_MD_IMG_RE.finditer(resolved_note)
        ):
            return None
        return {
            "external_id": external_id,
            "platform": platform,
            "sample_note": resolved_note,
        }

    valid_urls = [u for u in ordered_urls if is_allowed_image_url(u)]
    if not valid_urls:
        return None
    return {
        "external_id": external_id,
        "platform": platform,
        "image_urls": valid_urls,
    }


def _replace_statement_image_placeholders(statement: str, image_urls: list[str]) -> str:
    idx = 0

    def _sub(match: re.Match[str]) -> str:
        nonlocal idx
        if idx < len(image_urls):
            url = image_urls[idx]
            idx += 1
            return f"![diagram]({url})"
        return match.group(0)

    return _UNRECOVERED_IMG_TAG_RE.sub(_sub, statement)


def backfill_images_from_mmcode(
    entries: Iterable[dict[str, Any]],
    *,
    include_atcoder_statements: bool = True,
) -> tuple[int, int]:
    """Backfill verified CF sample_note diagrams and AtCoder statement diagrams from MMCode entries."""
    existing_by_id = {
        sp.external_id: sp
        for sp in SourceProblem.objects.filter(is_eligible=True).only(
            "id", "external_id", "platform", "statement", "sample_note"
        )
    }
    cf_updated = 0
    ac_updated = 0

    for entry in entries:
        patch = parse_mmcode_patch(entry)
        if patch is None:
            continue
        sp = existing_by_id.get(patch["external_id"])
        if sp is None:
            continue

        if (
            patch["platform"] == SourceProblem.Platform.CODEFORCES
            and sp.platform == SourceProblem.Platform.CODEFORCES
        ):
            new_note = patch["sample_note"]
            if new_note and new_note != sp.sample_note:
                sp.sample_note = new_note
                sp.save(update_fields=["sample_note"])
                cf_updated += 1
        elif (
            include_atcoder_statements
            and patch["platform"] == SourceProblem.Platform.ATCODER
            and sp.platform == SourceProblem.Platform.ATCODER
            and _UNRECOVERED_IMG_TAG_RE.search(sp.statement or "")
        ):
            new_stmt = _replace_statement_image_placeholders(sp.statement, patch["image_urls"])
            if new_stmt != sp.statement:
                sp.statement = new_stmt
                sp.save(update_fields=["statement"])
                ac_updated += 1

    return cf_updated, ac_updated


def _mmcode_zip_path_to_external_id(path: str) -> str | None:
    m_cf = _MMCODE_ZIP_CF_ENTRY_RE.search(path)
    if m_cf:
        return f"cf:{m_cf.group(1)}{m_cf.group(2).upper()}"
    m_ac = _MMCODE_ZIP_AC_ENTRY_RE.search(path)
    if m_ac:
        return f"ac:{m_ac.group(1).lower()}"
    return None


def iter_mmcode_local_file(path: Path) -> Iterator[dict[str, Any]]:
    """Read MMCode entries from a local .zip, .jsonl.gz, or .jsonl archive."""
    name_lower = path.name.lower()
    if name_lower.endswith(".zip"):
        with zipfile.ZipFile(path, "r") as zf:
            for info in zf.infolist():
                if info.filename.endswith("/data.json") or info.filename == "data.json":
                    if _mmcode_zip_path_to_external_id(info.filename) is None:
                        continue
                    with zf.open(info, "r") as fh:
                        yield json.loads(fh.read().decode("utf-8"))
        return
    if name_lower.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            for line in handle:
                stripped = line.strip()
                if stripped:
                    yield json.loads(stripped)
        return
    yield from iter_jsonl_file(path)


def iter_mmcode_zip_entries_remote(
    target_external_ids: set[str],
    *,
    zip_url: str = MMCODE_ZIP_URL,
    timeout: float = 30.0,
    max_workers: int = 6,
) -> Iterator[dict[str, Any]]:
    """Fetch only matching data.json entries from MMCode's remote ZIP via HTTP Range requests."""
    if not target_external_ids:
        return
    headers = {"User-Agent": "cp-trainer-ingest/1.0"}
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
        head = client.head(zip_url)
        head.raise_for_status()
        total_size = int(head.headers["content-length"])

        tail_start = max(0, total_size - 65536)
        tail = client.get(zip_url, headers={"Range": f"bytes={tail_start}-{total_size - 1}"})
        tail.raise_for_status()
        eocd_pos = tail.content.rfind(b"PK\x05\x06")
        if eocd_pos == -1:
            raise ValueError("Could not locate ZIP End-of-Central-Directory record.")
        _, _, _, _, cd_size, cd_offset = struct.unpack_from("<HHHHII", tail.content, eocd_pos + 4)

        cd_resp = client.get(
            zip_url, headers={"Range": f"bytes={cd_offset}-{cd_offset + cd_size - 1}"}
        )
        cd_resp.raise_for_status()
        cd_data = cd_resp.content

        targets: list[tuple[str, int, int, int]] = []
        pos = 0
        while pos < len(cd_data) and cd_data[pos : pos + 4] == b"PK\x01\x02":
            comp_method = struct.unpack_from("<H", cd_data, pos + 10)[0]
            comp_size = struct.unpack_from("<I", cd_data, pos + 20)[0]
            fname_len, extra_len, comment_len = struct.unpack_from("<HHH", cd_data, pos + 28)
            local_off = struct.unpack_from("<I", cd_data, pos + 42)[0]
            fname = cd_data[pos + 46 : pos + 46 + fname_len].decode("utf-8", errors="ignore")
            pos += 46 + fname_len + extra_len + comment_len

            ext_id = _mmcode_zip_path_to_external_id(fname)
            if ext_id and ext_id in target_external_ids:
                targets.append((fname, local_off, comp_size, comp_method))

        def _fetch_one(item: tuple[str, int, int, int]) -> dict[str, Any] | None:
            fname, local_off, comp_size, comp_method = item
            end_byte = min(total_size - 1, local_off + 30 + len(fname) + 512 + comp_size)
            resp = client.get(zip_url, headers={"Range": f"bytes={local_off}-{end_byte}"})
            resp.raise_for_status()
            raw = resp.content
            fn_len, ex_len = struct.unpack_from("<HH", raw, 26)
            start = 30 + fn_len + ex_len
            payload = raw[start : start + comp_size]
            body = payload if comp_method == 0 else zlib.decompress(payload, -zlib.MAX_WBITS)
            return json.loads(body.decode("utf-8"))

        with ThreadPoolExecutor(max_workers=max(1, max_workers)) as pool:
            for item_data in pool.map(_fetch_one, targets):
                if item_data is not None:
                    yield item_data
