"""The portability box on the admin home page."""

from __future__ import annotations

from django import template
from django.urls import reverse

from apps.portability.exporters import EXPORTERS
from apps.portability.importers import IMPORTERS
from shared.text import vietnamese_sort_key

register = template.Library()


@register.inclusion_tag("portability/export_box.html")
def export_box() -> dict[str, object]:
    # The module list only: the same in both modes, and admin is a PRIVATE-mode tool.
    importable = {importer.module for importer in IMPORTERS.all()}
    links = [
        (
            exporter.title,
            reverse("api:export_module", kwargs={"module": exporter.module}),
            reverse("portability:import", args=[exporter.module])
            if exporter.module in importable
            else "",
        )
        for exporter in sorted(
            EXPORTERS.all(), key=lambda exporter: vietnamese_sort_key(exporter.title)
        )
    ]
    return {"links": links}
