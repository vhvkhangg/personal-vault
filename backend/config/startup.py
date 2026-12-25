"""What both servers do before they serve (docs/modules/sync.md → Restore from the app (S8))."""

import logging
import sys

logger = logging.getLogger("config.startup")


def take_over_data() -> None:
    """Be the only program that uses the data, until this process ends, and first put right a
    restore that was cut off. Ends the process when it cannot. Call it after Django's set-up."""
    from apps.sync import services

    try:
        services.hold_data()
        services.finish_cut_off_restore()
    except services.AppRunning:
        sys.stderr.write(f"{services.ALREADY_RUNNING_MESSAGE}\n")
        sys.exit(services.ExitCode.ALREADY_RUNNING)
    except services.BackupError as error:
        sys.exit(str(error))  # on stderr, with code 1


def migrate_data() -> None:
    """Bring the database up to date. A damaged one that cannot be ends the process with the code
    that opens the restore page; on a whole one the failure surfaces, since an older backup is the
    wrong cure for a broken update."""
    from django.core.management import call_command
    from django.db import connection

    from apps.sync import services

    try:
        call_command("migrate", interactive=False)
    except Exception as error:  # damage shows as many kinds of error: the database says which
        connection.close()
        if services.look_at_database() is not services.LiveDatabase.DAMAGED:
            if services.is_disk_nearly_full():
                logger.error("cannot migrate on a nearly full disk (%s)", type(error).__name__)
                sys.exit(services.DISK_FULL_MESSAGE)
            raise
        # The type only: the message of the error may quote what the database holds.
        logger.error("a damaged database cannot be migrated (%s)", type(error).__name__)
        sys.stderr.write(
            "File dữ liệu của Personal Vault bị hỏng nên không mở được app; "
            "trang khôi phục sẽ mở lại.\n"
        )
        sys.exit(services.ExitCode.OPEN_RESTORE)
