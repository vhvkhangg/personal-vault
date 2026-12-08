"""List this machine's backups or restore a chosen copy with the app stopped."""

from argparse import ArgumentParser
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.sync import services
from apps.vault import services as vault


class Command(BaseCommand):
    help = "List or restore this machine's sealed backups."

    def add_arguments(self, parser: ArgumentParser) -> None:
        parser.add_argument("name", nargs="?")
        parser.add_argument("--list", action="store_true")
        parser.add_argument("--yes", action="store_true")
        parser.add_argument("--anyway", action="store_true", help="Allow an incomplete restore.")

    def _confirm(self, backup: services.BackupFile) -> bool:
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
        anyway = options["anyway"]
        if (listing and (name or yes or anyway)) or (not listing and not name):
            raise CommandError(
                "Dùng --list hoặc nhập tên file sao lưu, có thể kèm --yes và --anyway."
            )
        try:
            if listing:
                for copy in services.list_backups():
                    date = f"{copy.local_time:%Y-%m-%d %H:%M:%S}"
                    self.stdout.write(f"{copy.name}  {date}  {copy.size} byte")
                return
            restored = services.restore_backup(
                name,
                now=vault.clock.now(),
                confirm=None if yes else self._confirm,
                allow_incomplete=anyway,  # The CLI flag explicitly accepts losing these bundles.
                warn=self.stderr.write,
            )
        except services.BackupError as error:
            raise CommandError(str(error)) from None
        self.stdout.write("Đã khôi phục. Hãy mở lại Personal Vault." if restored else "Đã huỷ.")
