from __future__ import annotations

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from trainer.ingestion import (
    fetch_kenkoooo_metadata,
    iter_hf_dataset_rows,
    iter_jsonl_file,
    parse_atcoder_code_contests_row,
    parse_open_r1_cf_row,
    upsert_source_problems,
)


class Command(BaseCommand):
    help = "Ingest eligible Codeforces (open-r1/codeforces) and AtCoder (code_contests + Kenkoooo) problems."

    def add_arguments(self, parser) -> None:
        parser.add_argument(
            "--source",
            choices=["codeforces", "atcoder", "all"],
            default="all",
            help="Which platform(s) to ingest.",
        )
        parser.add_argument(
            "--limit",
            type=int,
            default=300,
            help="Max raw dataset rows to scan per platform.",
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
                raw_rows = iter_hf_dataset_rows("open-r1/codeforces", limit=limit)
            parsed_cf = []
            for idx, row in enumerate(raw_rows):
                if idx >= limit:
                    break
                parsed = parse_open_r1_cf_row(row)
                if parsed is not None:
                    parsed_cf.append(parsed)
            c, u = upsert_source_problems(parsed_cf)
            total_created += c
            total_updated += u
            self.stdout.write(f"Codeforces: +{c} created, {u} updated.")

        if source in ("atcoder", "all"):
            kenkoooo_models, kenkoooo_problems = fetch_kenkoooo_metadata()
            ac_file = options["atcoder_file"]
            if ac_file:
                path = Path(ac_file)
                if not path.is_file():
                    raise CommandError(f"AtCoder file not found: {path}")
                raw_rows = iter_jsonl_file(path)
            else:
                raw_rows = iter_hf_dataset_rows("deepmind/code_contests", limit=limit)
            parsed_ac = []
            for idx, row in enumerate(raw_rows):
                if idx >= limit:
                    break
                parsed = parse_atcoder_code_contests_row(row, kenkoooo_models, kenkoooo_problems)
                if parsed is not None:
                    parsed_ac.append(parsed)
            c, u = upsert_source_problems(parsed_ac)
            total_created += c
            total_updated += u
            self.stdout.write(f"AtCoder: +{c} created, {u} updated.")

        self.stdout.write(
            self.style.SUCCESS(
                f"Ingest complete: {total_created} created, {total_updated} updated."
            )
        )
