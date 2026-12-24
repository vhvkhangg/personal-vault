"""The first step of `scripts/start.cmd`: look at the data before anything opens it, and say with
the exit code what to start (`services.ExitCode`; 0 the app, 1 a problem, with its message)."""

from typing import Any

from django.core.management.base import BaseCommand

from apps.sync import services
from apps.vault import services as vault


class Command(BaseCommand):
    help = "Xem dữ liệu của app còn dùng được không, để biết mở app hay mở trang khôi phục."
    # Django's checks open the live database, which may be the very file that is damaged.
    requires_system_checks = ()

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            needs_page = services.needs_restore_page(now=vault.clock.now())
        except services.AppRunning:
            self.stderr.write(services.ALREADY_RUNNING_MESSAGE)
            raise SystemExit(services.ExitCode.ALREADY_RUNNING) from None
        except services.BackupError as error:
            self.stderr.write(str(error))
            raise SystemExit(1) from None
        raise SystemExit(services.ExitCode.OPEN_RESTORE if needs_page else 0)
