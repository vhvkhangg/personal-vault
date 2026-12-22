"""`manage.py sync_setup`: turn sync on without the page (docs/modules/sync.md → The key
(S5a), Turning on from the page (S5b)). Kept for tests and emergencies; both options are
optional."""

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
        parser.add_argument(
            "--folder",
            default="",
            help="Thư mục đồng bộ (để trống để app tự tìm).",
        )

    def handle(self, *args: Any, **options: Any) -> None:
        typed = options["folder"]
        try:
            machine = services.turn_on(
                folder=services.accepted_folder(typed) if typed else None,
                name=options["name"],
                now=vault.clock.now(),
            )
        except (services.SetupError, services.SyncError) as error:
            raise CommandError(error.public_message) from None
        self.stdout.write(f"Đã bật đồng bộ cho máy “{machine.name}”.")
