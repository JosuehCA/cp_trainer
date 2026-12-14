from django.core.management.base import BaseCommand

from trainer.problem_bank import seed_starter_problems


class Command(BaseCommand):
    help = "Seed the database with the bundled starter Codeforces & AtCoder problems."

    def handle(self, *args, **options) -> None:
        created = seed_starter_problems()
        self.stdout.write(self.style.SUCCESS(f"Seeded {created} new starter problem(s)."))
