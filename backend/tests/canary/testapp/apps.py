"""Test-only app for the canary scan (installed by config.settings.test only).

It gives the scan entries with text fields before any real module exists, one correct
endpoint set, and one deliberately leaky endpoint the scan must catch.
"""

from django.apps import AppConfig
from django.db.models import Q

PUBLIC_KIND = "canarytest.canarynote"
PRIVATE_KIND = "canarytest.secretnote"
CONDITIONAL_KIND = "canarytest.ratednote"  # PUBLIC by default only when rating >= 5
UNKNOWN_KIND = "canarytest.futurenote"  # never registered


class CanaryTestConfig(AppConfig):
    name = "tests.canary.testapp"
    label = "canarytest"
    verbose_name = "Canary test app"

    def ready(self) -> None:
        from apps.vault import kinds
        from config.api import api
        from tests.canary.testapp.api import leaky_router, router

        kinds.register(PUBLIC_KIND, public_by_default=True)
        kinds.register(PRIVATE_KIND, public_by_default=False)
        kinds.register(CONDITIONAL_KIND, public_by_default=Q(rating__gte=5))
        api.add_router("/canary-test/", router)
        api.add_router("/canary-leaky/", leaky_router)
