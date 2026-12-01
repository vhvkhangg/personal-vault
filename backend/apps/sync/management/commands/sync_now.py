"""`manage.py sync_now`: what the admin button does (docs/modules/sync.md → Slice 3).
Prints numbers, machine names and fixed messages only, never a record value."""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.sync import selectors, services
from apps.vault import services as vault
from shared.privacy import PrivacyMode


class Command(BaseCommand):
    help = "Send this machine's waiting changes and receive the other machine's bundles."

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            result = services.sync_now(now=vault.clock.now())
        except services.SyncError as error:
            raise CommandError(type(error).public_message) from None
        if result.sent is None:
            self.stdout.write("Không có thay đổi chờ gửi.")
        else:
            self.stdout.write(f"Đã gửi gói số {result.sent}.")
        self.stdout.write(f"Đã nhận {result.received} gói mới (chờ áp dụng ở bản sau).")
        # The owner's own command in their own terminal: the PRIVATE status view.
        for problem in selectors.machine_status(mode=PrivacyMode.PRIVATE).problems:
            self.stdout.write(f"{problem.machine}: {problem.message}")
