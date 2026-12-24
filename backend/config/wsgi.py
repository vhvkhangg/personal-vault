"""WSGI entry point used by waitress (`scripts/start.cmd`)."""

import os
import sys

from django.conf import settings
from django.core.wsgi import get_wsgi_application

# Dev by default: real use sets DJANGO_SETTINGS_MODULE explicitly in scripts\start.cmd,
# so nothing opens the real data by accident.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

application = get_wsgi_application()

# Automatic sync runs in the real app only (prod settings); development and tests sync
# on the button or the command.
if settings.SYNC_AUTOMATIC:
    from apps.sync import adapters, timer

    # Held until this process ends (docs/modules/sync.md → Restore from the app (S8)).
    if not adapters.app_lock.take():
        sys.stderr.write("Personal Vault hoặc một lần khôi phục đang chạy trên máy này rồi.\n")
        sys.exit(12)
    timer.start()
