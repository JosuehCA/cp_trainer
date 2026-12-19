from __future__ import annotations

import json
import zipfile
from pathlib import Path

from django.core.management import call_command

from trainer.ingestion import (
    backfill_cf_from_code_contests,
    backfill_images_from_mmcode,
    extract_mmcode_image_urls,
    map_cf_tags,
    parse_atcoder_code_contests_row,
    parse_code_contests_cf_patch,
    parse_open_r1_cf_row,
    resolve_mmcode_markdown_images,
    upsert_source_problems,
)
from trainer.models import SourceProblem
from trainer.problem_bank import normalize_atcoder_difficulty


def test_map_cf_tags_preserves_36_official_tags_and_drops_interactive():
    mapped = map_cf_tags(["DP", "binary search", "two pointers", "interactive", "unknown-tag", "2-sat"])
    assert mapped == ["2-sat", "binary search", "dp", "two pointers"]


def test_parse_open_r1_cf_row_accepts_editorial_problem_and_maps_tags():
    row = {
        "contest_id": "1800",
        "index": "E",
        "title": "Unforgivable Curse",
        "description": "There are N letters on a board. You can swap positions at distance k or k+1.",
        "input_format": "1 <= n <= 2e5",
        "output_format": "Print YES or NO.",
        "time_limit": 1.0,
        "memory_limit": 256.0,
        "examples": [
            {"input": "1\n6 3\ntalant\natltna\n", "output": "YES\n"},
            {"input": "1\n3 3\nabc\ncba\n", "output": "NO\n"},
        ],
        "note": "In the first test case, $$$n \\le 6$$$ and swapping indices $$$1$$$ and $$$4$$$ works.",
        "editorial": "Connect indices differing by k or k+1; every connected component can be freely permuted.",
        "rating": "1500",
        "tags": ["dp", "binary search", "implementation", "two pointers", "dsu"],
    }
    parsed = parse_open_r1_cf_row(row)
    assert parsed is not None
    assert parsed["external_id"] == "cf:1800E"
    assert parsed["platform"] == SourceProblem.Platform.CODEFORCES
    assert parsed["url"] == "https://codeforces.com/problemset/problem/1800/E"
    assert parsed["raw_difficulty"] == 1500
    assert parsed["normalized_difficulty"] == 1500
    assert parsed["topics"] == ["binary search", "dp", "dsu", "implementation", "two pointers"]
    assert "Time limit: 1.0s" in parsed["constraints_text"]
    assert "Output format:\nPrint YES or NO." in parsed["constraints_text"]
    assert parsed["sample_tests"] == [
        {"input": "1\n6 3\ntalant\natltna", "output": "YES"},
        {"input": "1\n3 3\nabc\ncba", "output": "NO"},
    ]
    assert "$$$n \\le 6$$$" in parsed["sample_note"]


def test_parse_open_r1_cf_row_rejects_missing_editorial_rating_or_image_statement():
    base = {
        "contest_id": "1800",
        "index": "A",
        "title": "Test",
        "description": "Given N balls in a row.",
        "editorial": "Sort and scan.",
        "rating": "1200",
        "tags": ["greedy"],
    }
    assert parse_open_r1_cf_row({**base, "editorial": ""}) is None
    assert parse_open_r1_cf_row({**base, "rating": None}) is None
    assert parse_open_r1_cf_row({**base, "rating": "unrated"}) is None
    assert parse_open_r1_cf_row({**base, "description": "Look at <img src='x.png'>"}) is None
    assert parse_open_r1_cf_row({**base, "tags": ["interactive"]}) is None


def test_parse_atcoder_code_contests_row_joins_kenkoooo_and_extracts_cpp_solution():
    kenkoooo_problems = {
        "abc250_d": {
            "id": "abc250_d",
            "contest_id": "abc250",
            "title": "D. 250-like Number",
        }
    }
    kenkoooo_models = {
        "abc250_d": {"difficulty": 650},
    }
    row = {
        "source": 5,  # AtCoder in deepmind/code_contests (1=CodeChef, 5=AtCoder)
        "name": "abc250_d. 250-like Number",
        "description": "Problem Statement\nCount positive integers k <= N of the form p * q^3 where p < q are primes.\nConstraints\n1 <= N <= 10^18",
        "public_tests": {
            "input": ["250\n", "1\n"],
            "output": ["2\n", "0\n"],
        },
        "solutions": {
            "language": [1, 2],  # 1=Python, 2=C++
            "solution": [
                "print(42)",
                "#include <bits/stdc++.h>\nusing namespace std;\nint main(){long long n;cin>>n;cout<<0;}",
            ],
        },
    }
    parsed = parse_atcoder_code_contests_row(row, kenkoooo_models, kenkoooo_problems)
    assert parsed is not None
    assert parsed["external_id"] == "ac:abc250_d"
    assert parsed["platform"] == SourceProblem.Platform.ATCODER
    assert parsed["url"] == "https://atcoder.jp/contests/abc250/tasks/abc250_d"
    assert parsed["raw_difficulty"] == 650
    assert parsed["normalized_difficulty"] == normalize_atcoder_difficulty(650)
    assert "#include <bits/stdc++.h>" in parsed["reference_solution"]
    assert parsed["sample_tests"] == [
        {"input": "250", "output": "2"},
        {"input": "1", "output": "0"},
    ]
    assert parsed["topics"] == []


def test_parse_atcoder_code_contests_row_matches_real_code_contests_name_format():
    kenkoooo_problems = {
        "abc173_b": {
            "id": "abc173_b",
            "contest_id": "abc173",
            "name": "Judge Status Summary",
            "title": "B. Judge Status Summary",
        },
        "panasonic2020_d": {
            "id": "panasonic2020_d",
            "contest_id": "panasonic2020",
            "name": "String Equivalence",
            "title": "D. String Equivalence",
        },
    }
    kenkoooo_models = {
        "abc173_b": {"difficulty": 30},
        "panasonic2020_d": {"difficulty": 750},
    }
    row_abc = {
        "source": 5,
        "name": "p02613 AtCoder Beginner Contest 173 - Judge Status Summary",
        "description": "Given N verdict strings AC, WA, TLE, RE, count occurrences of each.",
        "solutions": {"language": [2], "solution": ["int main() { return 0; }"]},
    }
    parsed_abc = parse_atcoder_code_contests_row(row_abc, kenkoooo_models, kenkoooo_problems)
    assert parsed_abc is not None
    assert parsed_abc["external_id"] == "ac:abc173_b"
    assert parsed_abc["url"] == "https://atcoder.jp/contests/abc173/tasks/abc173_b"

    row_named = {
        "source": 5,
        "name": "p02744 Panasonic Programming Contest 2020 - String Equivalence",
        "description": (
            "Print all standard-form strings of length N in lexicographical order.\n\n"
            "Examples\n\nInput\n1\n\nOutput\na\n\nInput\n2\n\nOutput\naa\nab\n"
        ),
        "solutions": {"language": [2], "solution": ["int main() { return 0; }"]},
    }
    parsed_named = parse_atcoder_code_contests_row(row_named, kenkoooo_models, kenkoooo_problems)
    assert parsed_named is not None
    assert parsed_named["external_id"] == "ac:panasonic2020_d"
    assert parsed_named["sample_tests"] == [
        {"input": "1", "output": "a"},
        {"input": "2", "output": "aa\nab"},
    ]


def test_backfill_cf_from_code_contests_restores_dropped_note_heading_and_broken_statement(
    db, make_source_problem
):
    sp = make_source_problem(
        external_id="cf:1487B",
        title="Cat Cycle",
        statement="Intro\n\n- bullet 1\n\n- bullet 2 dropped heading",
        sample_note="In the first cases n = 2:\n\n- hour 1: A=2, B=1\n\n- hour 1: A=3, B=1",
    )
    cc_row = {
        "source": 2,
        "name": "1487_B. Cat Cycle",
        "description": (
            "Suppose you are living with two cats: A and B.\n\n"
            "  * Cat A starts at n.\n"
            "  * Cat B starts at 1.\n\n"
            "Input\n\nTwo integers n and k.\n\n"
            "Output\n\nOne integer.\n\n"
            "Example\n\nInput\n\n1\n3 2\n\nOutput\n\n3\n\n"
            "Note\n\n"
            "In the first cases n = 2:\n\n"
            "  * hour 1: A=2, B=1\n\n"
            "If n = 3 then:\n"
            "  * hour 1: A=3, B=1\n"
        ),
    }
    patch = parse_code_contests_cf_patch(cc_row)
    assert patch is not None
    assert patch["external_id"] == "cf:1487B"
    assert "If n = 3 then:" in patch["sample_note"]

    notes_updated, stmts_repaired = backfill_cf_from_code_contests([cc_row])
    assert notes_updated == 1
    assert stmts_repaired == 1

    sp.refresh_from_db()
    assert "If n = 3 then:" in sp.sample_note
    assert "Suppose you are living with two cats" in sp.statement


def test_iter_hf_parquet_rows_reads_only_requested_columns_from_local_parquet(tmp_path: Path):
    import duckdb
    from trainer.ingestion import iter_hf_parquet_rows

    parquet_path = tmp_path / "sample_cf.parquet"
    con = duckdb.connect()
    con.execute(
        """
        COPY (
            SELECT
                '1800' AS contest_id,
                'A' AS "index",
                'Test Problem' AS title,
                'A sample description with concrete premise.' AS description,
                'Editorial text.' AS editorial,
                1000 AS rating,
                ['greedy'] AS tags,
                'HUGE_IGNORED_TEST_BLOB' AS official_tests
        ) TO ? (FORMAT PARQUET)
        """,
        [str(parquet_path)],
    )
    rows = list(
        iter_hf_parquet_rows(
            "open-r1/codeforces",
            columns=["contest_id", "index", "title", "description", "editorial", "rating", "tags"],
            parquet_urls=[str(parquet_path)],
            limit=10,
        )
    )
    assert len(rows) == 1
    assert rows[0]["contest_id"] == "1800"
    assert rows[0]["rating"] == 1000
    assert "official_tests" not in rows[0]


def test_parse_atcoder_row_rejects_japanese_only_or_missing_cpp_or_missing_difficulty():
    kenkoooo_problems = {
        "abc250_d": {"id": "abc250_d", "contest_id": "abc250", "title": "D. 250-like Number"}
    }
    kenkoooo_models = {"abc250_d": {"difficulty": 650}}
    valid = {
        "source": 5,
        "name": "abc250_d",
        "description": "Count integers up to N satisfying the rule.",
        "solutions": {"language": [2], "solution": ["int main(){return 0;}"]},
    }
    # CodeChef (source=1) must be rejected!
    assert (
        parse_atcoder_code_contests_row(
            {**valid, "source": 1},
            kenkoooo_models,
            kenkoooo_problems,
        )
        is None
    )
    # Japanese-only description
    assert (
        parse_atcoder_code_contests_row(
            {**valid, "description": "整数 N が与えられます。条件を満たす個数を求めよ。"},
            kenkoooo_models,
            kenkoooo_problems,
        )
        is None
    )
    # Python-only solution (no C++)
    assert (
        parse_atcoder_code_contests_row(
            {**valid, "solutions": {"language": [1], "solution": ["print(1)"]}},
            kenkoooo_models,
            kenkoooo_problems,
        )
        is None
    )
    # Missing difficulty
    assert parse_atcoder_code_contests_row(valid, {}, kenkoooo_problems) is None


def test_upsert_source_problems_is_idempotent_and_preserves_existing_atcoder_topics(db):
    record = {
        "external_id": "ac:abc250_d",
        "platform": SourceProblem.Platform.ATCODER,
        "title": "250-like Number",
        "url": "https://atcoder.jp/contests/abc250/tasks/abc250_d",
        "statement": "Count integers k <= N of the form p * q^3.",
        "constraints_text": "1 <= N <= 1e18",
        "reference_solution": "int main() { return 0; }",
        "raw_difficulty": 650,
        "normalized_difficulty": normalize_atcoder_difficulty(650),
        "topics": [],
        "is_eligible": True,
    }
    created, updated = upsert_source_problems([record])
    assert (created, updated) == (1, 0)

    # Simulate lazy AI topic backfill on AtCoder problem
    obj = SourceProblem.objects.get(external_id="ac:abc250_d")
    obj.topics = ["binary search", "number theory"]
    obj.save(update_fields=["topics"])

    # Re-ingesting with empty topics must preserve the backfilled topics
    created2, updated2 = upsert_source_problems([{**record, "title": "250-like Number (Updated)"}])
    assert (created2, updated2) == (0, 1)
    obj.refresh_from_db()
    assert obj.title == "250-like Number (Updated)"
    assert obj.topics == ["binary search", "number theory"]


def test_ingest_management_command_reads_local_cf_jsonl(db, tmp_path: Path):
    cf_file = tmp_path / "cf.jsonl"
    cf_file.write_text(
        json.dumps(
            {
                "contest_id": "1999",
                "index": "C",
                "title": "Showering",
                "description": "Alex has n scheduled tasks during a day of length m and needs s minutes to shower.",
                "input_format": "1 <= n <= 2e5",
                "time_limit": 2.0,
                "editorial": "Check gaps before first task, between adjacent tasks, and after last task.",
                "rating": "800",
                "tags": ["greedy", "sortings"],
            }
        )
        + "\n",
        encoding="utf-8",
    )
    call_command("ingest", "--source", "codeforces", "--cf-file", str(cf_file))
    obj = SourceProblem.objects.get(external_id="cf:1999C")
    assert obj.topics == ["greedy", "sortings"]
    assert obj.normalized_difficulty == 800


def test_mmcode_url_extraction_and_1based_markdown_resolution():
    # CF problem with an earlier tex-formula <img> at index 1 and two diagram PNGs at 2 and 3
    cf_html = (
        '<div class="problem-statement">'
        '<img class="tex-formula" src="https://espresso.codeforces.com/formula1.png">'
        '<div class="note">'
        '<img src="//espresso.codeforces.com/diag2.png">'
        '<img src="/predownloaded/diag3.png">'
        "</div></div>"
    )
    cf_urls = extract_mmcode_image_urls(cf_html, platform=SourceProblem.Platform.CODEFORCES)
    assert cf_urls == [
        "https://espresso.codeforces.com/formula1.png",
        "https://espresso.codeforces.com/diag2.png",
        "https://codeforces.com/predownloaded/diag3.png",
    ]
    resolved = resolve_mmcode_markdown_images(
        "Case 1:\n![image](images/cf_667_A/2.png)\nCase 2:\n![image](images/cf_667_A/3.png)\n"
        "Bad:\n![evil](https://evil.example/x.png)",
        cf_urls,
    )
    assert "![diagram](https://espresso.codeforces.com/diag2.png)" in resolved
    assert "![diagram](https://codeforces.com/predownloaded/diag3.png)" in resolved
    assert "evil.example" not in resolved

    # AtCoder HTML scopes to lang-en, filters site logo, and normalizes relative & legacy contest URLs
    ac_html = (
        '<img src="https://img.atcoder.jp/assets/atcoder.png">'
        '<span class="lang-ja"><img src="/img/abc054/ja_only.png"></span>'
        '<span class="lang-en">'
        '<img src="/img/abc054/en_diagram.png">'
        '<img src="http://img.atcoder.jp/abc054/en_diagram_2.png">'
        '<img src="http://arc059.contest.atcoder.jp/img/arc/059/E_sigmaf.gif">'
        "</span>"
    )
    ac_urls = extract_mmcode_image_urls(ac_html, platform=SourceProblem.Platform.ATCODER)
    assert ac_urls == [
        "https://atcoder.jp/img/abc054/en_diagram.png",
        "https://img.atcoder.jp/abc054/en_diagram_2.png",
        "https://img.atcoder.jp/arc/059/E_sigmaf.gif",
    ]


def test_backfill_images_from_mmcode_and_ingest_command_zip_offline(
    db, make_source_problem, tmp_path: Path
):
    cf_legacy = make_source_problem(
        external_id="cf:1324F",
        platform=SourceProblem.Platform.CODEFORCES,
        sample_note="<image> The picture for the first example.",
    )
    cf_post1600 = make_source_problem(
        external_id="cf:1900A",
        platform=SourceProblem.Platform.CODEFORCES,
        sample_note="In the first test case, the steps are shown below.",
    )
    ac_img = make_source_problem(
        external_id="ac:abc054_c",
        platform=SourceProblem.Platform.ATCODER,
        statement="Count Hamiltonian paths starting at vertex 1.\n\n<image>\n\nConstraints\n2 <= N <= 8",
    )

    entries = {
        "mmcode_dataset/cf_1324_F/data.json": {
            "problem_id": "cf_1324_F",
            "url": "https://codeforces.com/problemset/problem/1324/F",
            "note": "In the first example, $$$n = 9$$$:\n\n![image](images/cf_1324_F/1.png)",
            "raw_problem": '<img src="https://espresso.codeforces.com/c9bf2c66.png">',
        },
        "mmcode_dataset/cf_1900_A/data.json": {
            "problem_id": "cf_1900_A",
            "url": "https://codeforces.com/problemset/problem/1900/A",
            "note": "In the first test case:\n\n![image](images/cf_1900_A/1.png)",
            "raw_problem": '<img src="https://espresso.codeforces.com/fcc60cd6.png">',
        },
        "mmcode_dataset/ac_abc054_c/data.json": {
            "problem_id": "ac_abc054_c",
            "url": "https://atcoder.jp/contests/abc054/tasks/abc054_c",
            "raw_problem": (
                '<span class="lang-ja"><img src="/img/abc054/ja.png"></span>'
                '<span class="lang-en"><img src="/img/abc054/en.png"></span>'
            ),
        },
    }
    zip_path = tmp_path / "mmcode_sample.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for fname, payload in entries.items():
            zf.writestr(fname, json.dumps(payload))

    call_command("ingest", "--source", "images", "--mmcode-file", str(zip_path))

    cf_legacy.refresh_from_db()
    cf_post1600.refresh_from_db()
    ac_img.refresh_from_db()

    assert "![diagram](https://espresso.codeforces.com/c9bf2c66.png)" in cf_legacy.sample_note
    assert "$$$n = 9$$$" in cf_legacy.sample_note
    assert "<image>" not in cf_legacy.sample_note
    assert "![diagram](https://espresso.codeforces.com/fcc60cd6.png)" in cf_post1600.sample_note
    assert "![diagram](https://atcoder.jp/img/abc054/en.png)" in ac_img.statement
    assert "<image>" not in ac_img.statement

    # Re-running is idempotent (0 further updates)
    cf_again, ac_again = backfill_images_from_mmcode(entries.values())
    assert (cf_again, ac_again) == (0, 0)
