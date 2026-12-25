"""`manage.py sync_now`: runs the sync only, not the daily backup (unlike the admin button;
docs/modules/sync.md → Slice 3, One status line (S10)).
Prints numbers, machine names and fixed messages only, never a record value."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.sync import selectors, services
from apps.vault import services as vault
from shared.privacy import PrivacyMode


class Command(BaseCommand):
    help = "Gửi các thay đổi đang chờ của máy này và nhận gói của máy kia."

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            result = services.sync_now(now=vault.clock.now())
        except services.SyncError as error:
            raise CommandError(type(error).public_message) from None
        if result.sent is None:
            self.stdout.write("Không có thay đổi chờ gửi.")
        else:
            self.stdout.write(f"Đã gửi gói số {result.sent}.")
        self.stdout.write(f"Đã nhận {result.received} gói mới, áp dụng {result.applied} gói.")
        # The owner's own command in their own terminal: the PRIVATE status view.
        status = selectors.machine_status(mode=PrivacyMode.PRIVATE)
        if status.open_conflicts:  # no number: it counts records that may be PRIVATE
            self.stdout.write("Có xung đột đang chờ: xem trong admin.")
        for problem in status.problems:
            self.stdout.write(f"{problem.machine}: {problem.message}")
