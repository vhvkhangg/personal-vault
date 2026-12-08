"""Create a sealed database backup on demand."""

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.sync import services
from apps.vault import services as vault


class Command(BaseCommand):
    help = "Create and verify a sealed backup for this machine."

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            name = services.backup_now(now=vault.clock.now())
        except services.BackupError as error:
            raise CommandError(str(error)) from None
        self.stdout.write(f"Đã sao lưu {name}.")
