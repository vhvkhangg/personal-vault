"""`manage.py sync_setup`: turn sync on without typing a passphrase (docs/modules/sync.md →
The key (S5a)). Kept for tests and emergencies; `--name` is optional."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.sync import services
from apps.vault import services as vault


class Command(BaseCommand):
    help = "Bật đồng bộ cho máy này và tạo hoặc lấy chìa khóa trong thư mục đồng bộ."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--name",
            default=None,
            help="Tên máy này (để trống để app tự đặt).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            machine = services.turn_on(name=options["name"], now=vault.clock.now())
        except (services.SetupError, services.SyncError) as error:
            raise CommandError(error.public_message) from None
        self.stdout.write(f"Đã bật đồng bộ cho máy “{machine.name}”.")
