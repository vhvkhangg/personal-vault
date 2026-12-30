"""What the pages of the admin call a record. Django writes `str(obj)`, the id of most records
(`.claude/rules/privacy.md`), which tells the owner nothing.

Here and not in `vault.admin_kit`, because the admins of `users` and `reader` need it too and may
not import `vault` (docs/architecture.md → Dependencies between apps).
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from django.contrib import admin
from django.contrib.admin.options import IS_POPUP_VAR
from django.http import HttpRequest, HttpResponse
from django.template.response import TemplateResponse

if TYPE_CHECKING:
    _AdminBase = admin.ModelAdmin[Any]
else:
    _AdminBase = object

RECORD_NAME = "pv_record_name"  # on a record a page has read; the templates read it too


class RecordNameMixin(_AdminBase):
    """Where Django writes `str(obj)`, the pages say `record_name`: under the title, in the path
    (`users/templates/admin/`), in a question or refusal, and in what a small window hands back
    to its box. Never the `<title>`, an address, a log or `LogEntry`."""

    def record_name(self, obj: Any) -> str:
        """What the list already shows of a record that the page read in its mode. A module
        overrides it; without an answer, the kind."""
        text = str(obj)
        return self._kind() if text == str(obj.pk) else text

    def _kind(self) -> str:
        return str(self.opts.verbose_name)

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> Any | None:
        obj = super().get_object(request, object_id, from_field)
        if obj is not None:
            # Read now: a refused save leaves what was typed on the record.
            setattr(obj, RECORD_NAME, self.record_name(obj) or self._kind())
        return obj

    def render_change_form(
        self, request: HttpRequest, context: dict[str, Any], add: bool = False,
        change: bool = False, form_url: str = "", obj: Any = None,
    ) -> HttpResponse:  # fmt: skip
        if obj is not None:
            context["subtitle"] = getattr(obj, RECORD_NAME)
        return super().render_change_form(request, context, add, change, form_url, obj)

    def render_delete_form(self, request: HttpRequest, context: dict[str, Any]) -> HttpResponse:
        context["escaped_object"] = getattr(context["object"], RECORD_NAME)
        return super().render_delete_form(request, context)

    def response_add(
        self, request: HttpRequest, obj: Any, post_url_continue: str | None = None
    ) -> HttpResponse:
        response = super().response_add(request, obj, post_url_continue)
        return self._name_in_small_window(request, obj, response)

    def response_change(self, request: HttpRequest, obj: Any) -> HttpResponse:
        return self._name_in_small_window(request, obj, super().response_change(request, obj))

    def _name_in_small_window(
        self, request: HttpRequest, obj: Any, response: HttpResponse
    ) -> HttpResponse:
        """The window "+" or the pencil beside a box opens: the box shows the text it hands back."""
        if (
            IS_POPUP_VAR in request.POST
            and isinstance(response, TemplateResponse)
            and response.context_data is not None
        ):
            saved = self.get_object(request, str(obj.pk))
            handed = json.loads(response.context_data["popup_response_data"])
            # The window does not know the mode of the page that opened it. One made without the
            # PIN has no idle guard, so an NSFW name would stay on it after "Đóng NSFW".
            nameless = saved is None or getattr(saved, "nsfw", False)
            handed["obj"] = self._kind() if nameless else getattr(saved, RECORD_NAME)
            response.context_data["popup_response_data"] = json.dumps(handed)
        return response
