"""WSGI entry point of the restore page, which waitress runs instead of the app
(`scripts/start.cmd`; docs/modules/sync.md → Restore from the app (S8)).

It names no default settings, unlike `wsgi.py`: with those of the app it would serve the app."""

from django.core.wsgi import get_wsgi_application

from config.startup import take_over_data

application = get_wsgi_application()
take_over_data()
