"""List this machine's backups or restore a chosen copy with the app stopped."""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.sync import services
from apps.vault import services as vault


class Command(BaseCommand):
    help = "Liệt kê hoặc khôi phục các bản sao lưu mã hóa của máy này."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("name", nargs="?", help="Tên file sao lưu (xem bằng --list).")
        parser.add_argument("--list", action="store_true", help="Liệt kê các bản sao lưu.")
        parser.add_argument("--yes", action="store_true", help="Không hỏi xác nhận.")
        parser.add_argument(
            "--give-up",
            action="store_true",
            help="Khôi phục và bỏ hẳn các gói của máy này mà bản sao lưu không có (xem hướng dẫn).",
        )

    def _announce(self, choice: services.RestoreChoice) -> bool:
        if choice.given_up:
            first, last = choice.given_up[0], choice.given_up[-1]
            numbers = (
                f"gói {first:06d}" if first == last else f"các gói {first:06d}\u2013{last:06d}"
            )
            self.stdout.write(
                f"Bỏ hẳn {numbers} của máy này. Những gì máy kia chưa nhận từ các gói này "
                "sẽ mất; những gì nó đã nhận sẽ được gửi lại ở lần đồng bộ tới."
            )
        return True

    def _confirm(self, choice: services.RestoreChoice) -> bool:
        self._announce(choice)
        backup = choice.backup
        self.stdout.write(
            f"Khôi phục bản ngày {backup.local_time:%Y-%m-%d %H:%M:%S}? Gõ yes để tiếp tục."
        )
        try:
            return input().strip() == "yes"
        except EOFError:
            return False

    def handle(self, *args: Any, **options: Any) -> None:
        name = options["name"]
        listing = options["list"]
        yes = options["yes"]
        give_up = options["give_up"]
        if (listing and (name or yes or give_up)) or (not listing and not name):
            raise CommandError(
                "Dùng --list hoặc nhập tên file sao lưu, có thể kèm --yes và --give-up."
            )
        try:
            if listing:
                for copy in services.list_backups():
                    date = f"{copy.local_time:%Y-%m-%d %H:%M:%S}"
                    self.stdout.write(f"{copy.name}  {date}  {copy.size} byte")
                return
            restore = services.restore_backup_giving_up if give_up else services.restore_backup
            restored = restore(
                name,
                now=vault.clock.now(),
                confirm=self._announce if yes else self._confirm,
            )
        except services.BackupError as error:
            raise CommandError(str(error)) from None
        self.stdout.write("Đã khôi phục. Hãy mở lại Personal Vault." if restored else "Đã huỷ.")
