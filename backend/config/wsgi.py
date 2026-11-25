"""WSGI entry point used by waitress (`scripts/start.cmd`)."""

import os

from django.core.wsgi import get_wsgi_application

# Dev by default: real use sets DJANGO_SETTINGS_MODULE explicitly in scripts\start.cmd,
# so nothing opens the real data by accident.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.dev")

application = get_wsgi_application()
