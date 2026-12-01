"""`manage.py sync_setup`: this machine's name and the shared passphrase, once per
machine (docs/modules/sync.md → Slice 2). Everything is asked first and saved only when
all is right. The passphrase is typed twice without echo and never printed or logged; a
window that cannot hide typing (no console) is refused."""

from __future__ import annotations

import getpass
import sys
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.views.decorators.debug import sensitive_variables

from apps.sync import services


class Command(BaseCommand):
    help = "Set this machine's name and the shared sync passphrase."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--passphrase-only", action="store_true", help="Type the passphrase again only."
        )

    @sensitive_variables("secret")
    def handle(self, *args: Any, **options: Any) -> None:
        if not sys.stdin.isatty():
            raise CommandError("Chạy lệnh này trong cửa sổ PowerShell hoặc cmd (để ẩn passphrase).")
        name = None
        if not options["passphrase_only"]:
            name = input("Tên máy này (vd. desktop, laptop): ").strip()
        secret = getpass.getpass("Passphrase (ít nhất 12 ký tự): ")
        if getpass.getpass("Nhập lại passphrase: ") != secret:
            raise CommandError("Hai lần nhập passphrase không khớp; chưa lưu gì.")
        try:
            services.check_passphrase(secret)
            if name is not None:
                services.set_machine_name(name)
            services.set_passphrase(secret)
        except services.SetupError as error:
            raise CommandError(type(error).public_message) from None
        self.stdout.write("Đã lưu. Passphrase nằm trong Windows Credential Manager.")
