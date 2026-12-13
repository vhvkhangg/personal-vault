"""`manage.py reset_pin`: forget a PIN the owner can no longer remember.

Run by the owner in a terminal on the machine itself (README → Forgot the PIN). Afterwards
the owner sets a new PIN on /privacy/pin/ with the account password.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.users import services

CONFIRM_WORD = "RESET"


class Command(BaseCommand):
    help = "Quên PIN hiện tại để đặt PIN mới bằng mật khẩu tài khoản."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--yes", action="store_true", help="Không hỏi xác nhận (dùng cho test)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not options["yes"]:
            answer = input(f"Gõ {CONFIRM_WORD} để quên PIN hiện tại: ")
            if answer.strip() != CONFIRM_WORD:
                raise CommandError("Chưa thay đổi gì.")
        if services.reset_pin():
            self.stdout.write("Đã quên PIN. Đăng nhập rồi đặt PIN mới tại /privacy/pin/.")
        else:
            self.stdout.write("Chưa có PIN nào; không thay đổi gì.")
