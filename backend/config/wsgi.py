"""WSGI entry point used by waitress (`scripts/start.cmd`)."""

import os

from django.conf import settings
from django.core.management import call_command
from django.core.wsgi import get_wsgi_application
from django.db import connection

from config.startup import take_over_data

# Dev by default: real use sets DJANGO_SETTINGS_MODULE explicitly in scripts\start.cmd,
# so nothing opens the real data by accident.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

application = get_wsgi_application()

# The real app only (prod settings): development and tests migrate by hand, and sync on the
# button or the command.
if settings.SYNC_AUTOMATIC:
    from apps.sync import timer

    take_over_data()
    # Not in a step of its own before this one: without the lock it could make an empty database
    # while a restore swaps the files, or before a cut-off one is put right.
    call_command("migrate", interactive=False)
    connection.close()  # this thread only listens from now on
    timer.start()
