"""Test-only app for the canary scan (installed by config.settings.test only).

It gives the scan entries with text fields before any real module exists, one correct
endpoint set, and one deliberately leaky endpoint the scan must catch.
"""

from django.apps import AppConfig
from django.db.models import Q

PUBLIC_KIND = "canarytest.canarynote"
PRIVATE_KIND = "canarytest.secretnote"
CONDITIONAL_KIND = "canarytest.ratednote"  # PUBLIC by default only when rating >= 5
JOINED_KIND = "canarytest.joinednote"  # PUBLIC by default only when body starts "shown"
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

        register(PUBLIC_KIND, public_by_default=True)
        register(PRIVATE_KIND, public_by_default=False)
        register(CONDITIONAL_KIND, public_by_default=Q(rating__gte=5))
        # A condition on the child table, as real modules write them (LEFT JOIN).
        register(JOINED_KIND, public_by_default=Q(canarynote__body__startswith="shown"))
        # Module text in the search document: every note body (PRIVATE ones carry the
        # canary), so the scan covers text that comes from a search source.
        for kind in (PUBLIC_KIND, PRIVATE_KIND, CONDITIONAL_KIND, JOINED_KIND, UNKNOWN_KIND):
            search_sources.register(kind, note_body)
        api.add_router("/canary-test/", router)
        api.add_router("/canary-leaky/", leaky_router)
