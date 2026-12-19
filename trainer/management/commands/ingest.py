from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from trainer.ingestion import (
    ATCODER_PARQUET_COLUMNS,
    CF_PARQUET_COLUMNS,
    CODE_CONTESTS_CF_COLUMNS,
    _build_kenkoooo_title_indexes,
    backfill_cf_from_code_contests,
    backfill_images_from_mmcode,
    fetch_kenkoooo_metadata,
    iter_hf_parquet_rows,
    iter_jsonl_file,
    iter_mmcode_local_file,
    iter_mmcode_zip_entries_remote,
    parse_atcoder_code_contests_row,
    parse_open_r1_cf_row,
    upsert_source_problems,
)
from trainer.models import SourceProblem


class Command(BaseCommand):
    help = "Ingest eligible Codeforces (open-r1/codeforces) and AtCoder (code_contests + Kenkoooo) problems."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--source",
            choices=["codeforces", "codeforces-notes", "atcoder", "images", "all"],
            default="all",
            help=(
                "Which platform(s) to ingest (codeforces-notes repairs CF notes/statements from "
                "deepmind/code_contests; images backfills diagram URLs from likaixin/MMCode)."
            ),
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=1000,
            help="Max candidate dataset rows to scan per platform (0 = all shards).",
        )
        parser.add_argument(
            "--cf-file",
            type=str,
            default="",
            help="Optional local JSONL file of open-r1/codeforces rows.",
        )
        parser.add_argument(
            "--atcoder-file",
            type=str,
            default="",
            help="Optional local JSONL file of deepmind/code_contests rows.",
        )
        parser.add_argument(
            "--mmcode-file",
            type=str,
            default="",
            help="Optional local likaixin/MMCode .zip, .jsonl.gz, or .jsonl archive.",
        )

    def handle(self, *args, **options) -> None:
        source = options["source"]
        limit = options["limit"]
        total_created = 0
        total_updated = 0

        if source in ("codeforces", "all"):
            cf_file = options["cf_file"]
            if cf_file:
                path = Path(cf_file)
                if not path.is_file():
                    raise CommandError(f"CF file not found: {path}")
                raw_rows = iter_jsonl_file(path)
            else:
                self.stdout.write("Streaming Codeforces metadata/editorials from open-r1/codeforces Parquet...")
                raw_rows = iter_hf_parquet_rows(
                    "open-r1/codeforces",
                    columns=CF_PARQUET_COLUMNS,
                    where_sql="editorial IS NOT NULL AND length(trim(editorial)) > 0 AND rating IS NOT NULL",
                    limit=limit,
                )
            parsed_cf = []
            for idx, row in enumerate(raw_rows):
                if limit > 0 and idx >= limit:
                    break
                parsed = parse_open_r1_cf_row(row)
                if parsed is not None:
                    parsed_cf.append(parsed)
            c, u = upsert_source_problems(parsed_cf)
            total_created += c
            total_updated += u
            self.stdout.write(f"Codeforces: +{c} created, {u} updated (from {len(parsed_cf)} eligible).")

        if source in ("codeforces-notes", "all"):
            self.stdout.write("Backfilling uncorrupted Codeforces notes from deepmind/code_contests Parquet...")
            cf_cc_rows = iter_hf_parquet_rows(
                "deepmind/code_contests",
                columns=CODE_CONTESTS_CF_COLUMNS,
                where_sql="source = 2",
                limit=limit,
            )
            notes_fixed, stmts_fixed = backfill_cf_from_code_contests(cf_cc_rows)
            self.stdout.write(
                f"Codeforces notes backfill: {notes_fixed} notes updated, {stmts_fixed} broken statements repaired."
            )

        if source in ("atcoder", "all"):
            self.stdout.write("Fetching Kenkoooo AtCoder problem metadata & difficulty ratings...")
            kenkoooo_models, kenkoooo_problems = fetch_kenkoooo_metadata()
            title_indexes = _build_kenkoooo_title_indexes(kenkoooo_problems)
            ac_file = options["atcoder_file"]
            if ac_file:
                path = Path(ac_file)
                if not path.is_file():
                    raise CommandError(f"AtCoder file not found: {path}")
                raw_rows = iter_jsonl_file(path)
            else:
                self.stdout.write("Streaming AtCoder problems from deepmind/code_contests Parquet...")
                raw_rows = iter_hf_parquet_rows(
                    "deepmind/code_contests",
                    columns=ATCODER_PARQUET_COLUMNS,
                    where_sql="source = 5",
                    limit=limit,
                )
            parsed_ac = []
            for idx, row in enumerate(raw_rows):
                if limit > 0 and idx >= limit:
                    break
                parsed = parse_atcoder_code_contests_row(
                    row,
                    kenkoooo_models,
                    kenkoooo_problems,
                    title_indexes=title_indexes,
                )
                if parsed is not None:
                    parsed_ac.append(parsed)
                    if len(parsed_ac) >= 25:
                        c, u = upsert_source_problems(parsed_ac)
                        total_created += c
                        total_updated += u
                        self.stdout.write(f"  AtCoder batch saved: +{c} created, {u} updated...")
                        parsed_ac.clear()
            if parsed_ac:
                c, u = upsert_source_problems(parsed_ac)
                total_created += c
                total_updated += u
            self.stdout.write(f"AtCoder batch complete.")

        if source in ("images", "all"):
            mmcode_file = options["mmcode_file"]
            if mmcode_file:
                path = Path(mmcode_file)
                if not path.is_file():
                    raise CommandError(f"MMCode file not found: {path}")
                mm_entries = iter_mmcode_local_file(path)
            else:
                target_ids = set(
                    SourceProblem.objects.filter(is_eligible=True).values_list(
                        "external_id", flat=True
                    )
                )
                self.stdout.write(
                    f"Fetching matching MMCode diagram metadata via HTTP Range requests "
                    f"(scanning against {len(target_ids)} eligible problems)..."
                )
                mm_entries = iter_mmcode_zip_entries_remote(target_ids)
            cf_imgs, ac_imgs = backfill_images_from_mmcode(mm_entries)
            self.stdout.write(
                f"MMCode image backfill: {cf_imgs} CF sample notes updated, "
                f"{ac_imgs} AtCoder statements updated."
            )

        self.stdout.write(
            self.style.SUCCESS(
                f"Ingest complete: {total_created} created, {total_updated} updated."
            )
        )
