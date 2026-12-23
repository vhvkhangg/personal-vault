"""Export API (docs/modules/portability.md → API)."""

# No `from __future__ import annotations`: ninja builds query-parameter models from the
# real types.
from django.http import HttpRequest, HttpResponse
from ninja import Router, Schema

from apps.portability import selectors
from apps.vault import services as vault
from apps.vault.schemas import ErrorOut
from shared.privacy import nsfw_only, request_mode

router = Router(tags=["export"])


class ExportModuleOut(Schema):
    module: str
    title: str


@router.get("", response=list[ExportModuleOut], summary="Modules that can be exported")
def list_exports(request: HttpRequest) -> list[ExportModuleOut]:
    exporters = selectors.list_exports(mode=request_mode(request), only_nsfw=nsfw_only(request))
    return [ExportModuleOut(module=e.module, title=e.title) for e in exporters]


@router.get(
    "/{module}",
    response={200: None, 400: ErrorOut, 404: ErrorOut},
    summary="Download one module as a markdown file",
    url_name="export_module",
)
def export_module(request: HttpRequest, module: str) -> HttpResponse:
    exported = selectors.export_module(
        module,
        mode=request_mode(request),
        only_nsfw=nsfw_only(request),
        now=vault.clock.now(),
        fetch_site=request.headers.get("Sec-Fetch-Site"),
    )
    response = HttpResponse(exported.text, content_type="text/markdown; charset=utf-8")
    response["Content-Disposition"] = f'attachment; filename="{exported.file_name}"'
    return response
