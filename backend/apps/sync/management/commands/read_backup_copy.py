"""The child process that reads one backup for the app (`apps.sync.backup_copy`)."""

import sys
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.sync import backup_copy

_ONLY_FOR_THE_APP = "Lệnh này chỉ để app tự dùng, không cần chạy tay."


class Command(BaseCommand):
    help = f"Đọc một bản sao lưu để xem bản cũ. {_ONLY_FOR_THE_APP}"
    requires_system_checks = ()

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            answer = backup_copy.read_copy(sys.stdin.buffer)
        except backup_copy.OnlyForTheApp:
            raise CommandError(_ONLY_FOR_THE_APP) from None
        except Exception:
            # Its text may hold what the backup holds. The app only needs to know that it failed.
            raise SystemExit(1) from None
        self.stdout.write(answer, ending="")
