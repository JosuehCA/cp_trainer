from __future__ import annotations

import os

from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand
from django.db import IntegrityError

User = get_user_model()


class Command(BaseCommand):
    help = (
        "Idempotently create an initial superadmin when BOOTSTRAP_SUPERADMIN_USERNAME "
        "and BOOTSTRAP_SUPERADMIN_PASSWORD environment variables are set."
    )

    def handle(self, *args, **options) -> None:
        username = os.environ.get("BOOTSTRAP_SUPERADMIN_USERNAME", "").strip()
        password = os.environ.get("BOOTSTRAP_SUPERADMIN_PASSWORD", "").strip()
        email = os.environ.get("BOOTSTRAP_SUPERADMIN_EMAIL", "").strip()

        if not username or not password:
            return

        if User.objects.filter(username=username).exists():
            self.stdout.write(f"Superadmin '{username}' already exists; skipping.")
            return

        try:
            User.objects.create_superuser(
                username=username,
                email=email,
                password=password,
            )
            self.stdout.write(self.style.SUCCESS(f"Created superadmin '{username}'."))
        except IntegrityError:
            self.stdout.write(f"Superadmin '{username}' already created by another process.")
