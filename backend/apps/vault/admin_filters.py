"""Filters shared by the PRIVATE outbox and conflict admin lists."""

from typing import Any

from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest

from apps.vault.selectors import RECORD_LABELS


class RecordTypeFilter(admin.SimpleListFilter):
    title = "loại bản ghi"
    parameter_name = "entity"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return list(RECORD_LABELS.items())

    def queryset(self, request: HttpRequest, queryset: QuerySet[Any]) -> QuerySet[Any]:
        entity = self.value()
        return queryset.filter(entity=entity) if entity in RECORD_LABELS else queryset
