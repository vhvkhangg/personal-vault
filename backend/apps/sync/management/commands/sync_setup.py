"""`manage.py sync_setup`: this machine's name and the shared passphrase, once per
machine (docs/modules/sync.md → Slice 2). Everything is asked first and saved only when
all is right. The passphrase is typed twice without echo and never printed or logged; a
window that cannot hide typing (no console) is refused."""

from __future__ import annotations

import getpass
import sys
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.views.decorators.debug import sensitive_variables

from apps.sync import services

_OTHER_MACHINE_PROMPT = "Đã có máy nào khác dùng Personal Vault này chưa? (c = có, k = chưa): "
_NO_SYNC_DIR_NOTE = (
    "Chưa đặt PV_SYNC_DIR nên chưa kiểm được passphrase với máy kia; app sẽ kiểm ở lần đồng bộ đầu."
)


class Command(BaseCommand):
    help = "Đặt tên máy này và passphrase đồng bộ dùng chung."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--passphrase-only", action="store_true", help="Chỉ nhập lại passphrase."
        )

    @sensitive_variables("secret", "cleaned")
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
            cleaned = services.check_passphrase(secret)
            if name is not None:
                services.check_machine_name(name)
        except services.SetupError as error:
            raise CommandError(type(error).public_message) from None

        check = services.check_folder_passphrase(cleaned)
        if check.status is services.IdentityCheckStatus.CANNOT_OPEN:
            raise CommandError(
                f"Passphrase này không mở được dữ liệu của máy “{check.machine}”. "
                "Gõ lại đúng passphrase đã đặt ở máy đó; chưa lưu gì."
            )
        if check.status is services.IdentityCheckStatus.UNREADABLE:
            if check.machine is not None:
                raise CommandError(
                    f"Chưa đọc được file của máy “{check.machine}” trong thư mục đồng bộ. "
                    "Đợi Google Drive tải xong rồi chạy lại; chưa lưu gì."
                )
            raise CommandError(
                "Không đọc được thư mục đồng bộ. Đợi Google Drive tải xong rồi chạy lại; "
                "chưa lưu gì."
            )
        if check.status is services.IdentityCheckStatus.NO_FILES and not services.has_machine():
            while True:
                answer = input(_OTHER_MACHINE_PROMPT).strip().casefold()
                if answer == "c":
                    raise CommandError(
                        "Chưa thấy máy kia trong thư mục đồng bộ. "
                        "Đợi Google Drive tải xong rồi chạy lại; chưa lưu gì."
                    )
                if answer == "k":
                    break

        try:
            with transaction.atomic():
                if name is not None:
                    services.set_machine_name(name)
                services.set_passphrase(cleaned)
        except services.SetupError as error:
            raise CommandError(type(error).public_message) from None

        self.stdout.write("Đã lưu. Passphrase nằm trong Windows Credential Manager.")
        if check.status is services.IdentityCheckStatus.NO_FOLDER:
            self.stdout.write(_NO_SYNC_DIR_NOTE)
