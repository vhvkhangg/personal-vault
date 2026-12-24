"""What both servers do before they serve (docs/modules/sync.md → Restore from the app (S8))."""

import sys


def take_over_data() -> None:
    """Be the only program that uses the data, until this process ends, and first put right a
    restore that was cut off. Ends the process when it cannot. Call it after Django's set-up."""
    from apps.sync import services

    try:
        services.hold_data()
        services.finish_cut_off_restore()
    except services.AppRunning:
        sys.stderr.write("Personal Vault hoặc một lần khôi phục đang chạy trên máy này rồi.\n")
        sys.exit(services.ExitCode.ALREADY_RUNNING)
    except services.BackupError as error:
        sys.exit(str(error))  # on stderr, with code 1
