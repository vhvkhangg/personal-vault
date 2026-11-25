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
    help = "Forget the PIN so a new one can be set with the account password."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--yes", action="store_true", help="Do not ask for confirmation (for tests)."
        )

    def handle(self, *args: Any, **options: Any) -> None:
        if not options["yes"]:
            answer = input(f"Type {CONFIRM_WORD} to forget the current PIN: ")
            if answer.strip() != CONFIRM_WORD:
                raise CommandError("Nothing changed.")
        if services.reset_pin():
            self.stdout.write("PIN forgotten. Set a new one at /privacy/pin/.")
        else:
            self.stdout.write("No PIN was set; nothing changed.")
