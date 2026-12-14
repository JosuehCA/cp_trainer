import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from trainer.problem_bank import import_topics_map


class Command(BaseCommand):
    help = "Merge offline-curated problem tags from a JSON file mapping external_id -> list[str]."

    def add_arguments(self, parser) -> None:
        parser.add_argument("json_file", type=str, help="Path to JSON file mapping external_id -> topics.")

    def handle(self, *args, **options) -> None:
        path = Path(options["json_file"])
        if not path.is_file():
            raise CommandError(f"File not found: {path}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise CommandError("Expected a JSON object mapping external_id -> list of tags.")
        updated = import_topics_map(payload)
        self.stdout.write(self.style.SUCCESS(f"Updated topics on {updated} problem(s)."))
