"""Test-only app for the canary scan (installed by config.settings.test only).

It gives the scan entries with text fields before any real module exists, one correct
endpoint set, and one deliberately leaky endpoint the scan must catch.
"""

from django.apps import AppConfig

MARKABLE_KIND = "canarytest.canarynote"  # may be marked NSFW
PLAIN_KIND = "canarytest.plainnote"  # may not
UNKNOWN_KIND = "canarytest.futurenote"  # never registered


class CanaryTestConfig(AppConfig):
    name = "tests.canary.testapp"
    label = "canarytest"
    verbose_name = "Canary test app"

    def ready(self) -> None:
        from apps.vault import search_sources
        from apps.vault.kinds import register
        from config.api import api
        from tests.canary.testapp.api import leaky_router, router
        from tests.canary.testapp.search import note_body

        register(MARKABLE_KIND, can_be_nsfw=True)
        register(PLAIN_KIND)
        # Module text in the search document: every note body (NSFW ones carry the
        # canary), so the scan covers text that comes from a search source.
        for kind in (MARKABLE_KIND, PLAIN_KIND, UNKNOWN_KIND):
            search_sources.register(kind, note_body)
        api.add_router("/canary-test/", router)
        api.add_router("/canary-leaky/", leaky_router)
