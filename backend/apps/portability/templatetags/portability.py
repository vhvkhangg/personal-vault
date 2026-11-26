"""The "Xuất dữ liệu" box on the admin home page (docs/modules/portability.md → API)."""

from __future__ import annotations

from django import template
from django.urls import reverse

from apps.portability.exporters import EXPORTERS

register = template.Library()


@register.inclusion_tag("portability/export_box.html")
def export_box() -> dict[str, object]:
    # The module list only: the same in both modes, and admin is a PRIVATE-mode tool.
    links = [
        (exporter.title, reverse("api:export_module", kwargs={"module": exporter.module}))
        for exporter in EXPORTERS.all()
    ]
    return {"links": links}
