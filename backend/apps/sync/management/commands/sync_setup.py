"""`manage.py sync_setup`: this machine's name and the shared passphrase, once per
machine (docs/modules/sync.md → Slice 2). The passphrase is typed twice without echo and
is never printed or logged."""

from __future__ import annotations

import getpass
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.sync import services


class Command(BaseCommand):
    help = "Set this machine's name and the shared sync passphrase."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--passphrase-only", action="store_true", help="Type the passphrase again only."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            if not options["passphrase_only"]:
                name = input("Tên máy này (vd. desktop, laptop): ").strip()
                services.set_machine_name(name)
            secret = getpass.getpass("Passphrase (ít nhất 12 ký tự): ")
            if getpass.getpass("Nhập lại passphrase: ") != secret:
                raise CommandError("Hai lần nhập passphrase không khớp; chưa lưu gì.")
            services.set_passphrase(secret)
        except services.SetupError as error:
            raise CommandError(type(error).public_message) from None
        self.stdout.write("Đã lưu. Passphrase nằm trong Windows Credential Manager.")
