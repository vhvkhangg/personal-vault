"""The portability box on the admin home page."""

from __future__ import annotations

from dataclasses import dataclass

from django import template
from django.urls import reverse

from apps.portability import selectors
from apps.portability.importers import IMPORTERS
from apps.vault.admin_kit import api_address
from shared.privacy import PrivacyMode, request_mode
from shared.text import vietnamese_sort_key

register = template.Library()


@dataclass(frozen=True)
class ExportLinks:
    title: str
    url: str
    import_url: str  # empty when the module has no import
    nsfw_title: str  # both empty without the PIN, and for a kind that cannot be NSFW
    nsfw_url: str


@register.inclusion_tag("portability/export_box.html", takes_context=True)
def export_box(context: template.Context) -> dict[str, object]:
    mode = request_mode(context["request"])
    importable = {importer.module for importer in IMPORTERS.all()}
    section: dict[str, str] = {}  # module → title of its NSFW file
    if mode is PrivacyMode.PRIVATE:
        section = {e.module: e.title for e in selectors.list_exports(mode=mode, only_nsfw=True)}
    links = [
        ExportLinks(
            title=exporter.title,
            url=api_address("export_module", exporter.module, mode=PrivacyMode.PUBLIC),
            import_url=reverse("portability:import", args=[exporter.module])
            if exporter.module in importable
            else "",
            nsfw_title=section.get(exporter.module, ""),
            nsfw_url=api_address("export_module", exporter.module, mode=mode)
            if exporter.module in section
            else "",
        )
        for exporter in sorted(
            selectors.list_exports(mode=mode),
            key=lambda exporter: vietnamese_sort_key(exporter.title),
        )
    ]
    return {"links": links}
