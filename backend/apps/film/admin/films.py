"""Film admin. Every write goes through the services: film's own for the film's fields,
vault's for the NSFW mark and the trash (AGENTS.md hard rule 4)."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, ClassVar, cast
from uuid import UUID

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest
from django.urls import reverse
from django.utils.html import format_html, format_html_join

from apps.fiction import selectors as selectors_fiction
from apps.film import selectors, services
from apps.film.models import STATUS_LABELS, Episode, Film
from apps.people import selectors as selectors_people
from apps.vault import services as vault
from apps.vault.admin_arcs import ArcsAdminMixin
from apps.vault.admin_kit import (
    EntryAdminMixin,
    EntryChoiceField,
    NamedEntryForm,
    number_formfield,
)
from apps.vault.admin_parts import marked_part_line
from apps.vault.models import WORK_FIELD_ORDER, WORK_YEAR_MESSAGE, NameLanguage
from shared.privacy import request_mode
from shared.work_place import show_episode

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    AdminBase = admin.ModelAdmin[Film]
else:
    AdminBase = admin.ModelAdmin

FILM_FIELDS = ("format", "style", "adapted_from")
FORM_FIELDS = [*FILM_FIELDS, *WORK_FIELD_ORDER]
_AFTER_REVIEW = FORM_FIELDS.index("review") + 1
MARKED_EPISODES_ATTR = "pv_marked_episodes"  # set by `get_object`, read by `marked_episodes`
SEASONS_ATTR = "pv_seasons"  # set by `get_object`, read by `episodes`
CREDITS_ATTR = "pv_credits"  # set by `get_object`, read by `credits`


class AdaptedFilter(admin.SimpleListFilter):
    """Chuyển thể từ truyện (what the owner calls live action): read from the selector's
    source annotation, so a story this mode cannot see counts as none."""

    title = "chuyển thể từ truyện"
    parameter_name = "adapted"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [("yes", "Có"), ("no", "Không")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Film]) -> QuerySet[Film]:
        if self.value() not in ("yes", "no"):
            return queryset
        return queryset.filter(**{f"{selectors.SOURCE}__isnull": self.value() == "no"})


class SourceFilter(admin.SimpleListFilter):
    """The films made from one story (the story page links here with `?source=<id>`)."""

    title = "từ truyện"
    parameter_name = "source"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        chosen = request.GET.get(self.parameter_name) or ""
        try:
            UUID(chosen)
        except ValueError:
            return []  # not an id: no choice to show, and the filter ignores it
        return [(chosen, "Truyện đang chọn")]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Film]) -> QuerySet[Film]:
        try:
            source = UUID(self.value() or "")
        except ValueError:
            return queryset
        return queryset.filter(**{selectors.SOURCE: source})


class StatusFilter(admin.SimpleListFilter):
    """The status filter with this module's labels ("xem")."""

    title = "trạng thái"
    parameter_name = "status"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return list(STATUS_LABELS.items())

    def queryset(self, request: HttpRequest, queryset: QuerySet[Film]) -> QuerySet[Film]:
        value = self.value()
        return queryset.filter(status=value) if value else queryset


class FilmForm(NamedEntryForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._set_name_example("Mùa hè năm ấy")
        if not self.instance._state.adding:  # a source this mode hides starts as none
            self.initial["adapted_from"] = getattr(self.instance, selectors.SOURCE, None)

    status = forms.ChoiceField(
        choices=[("", "---------"), *STATUS_LABELS.items()], required=False, label="Trạng thái"
    )

    class Meta:
        model = Film
        fields = FORM_FIELDS
        formfield_callback = number_formfield  # `year`
        error_messages: ClassVar[dict[str, Any]] = {
            "year": dict.fromkeys(("invalid", "min_value", "max_value"), WORK_YEAR_MESSAGE)
        }

    def clean_adapted_from(self) -> Any:
        source = self.cleaned_data["adapted_from"]
        if not self.instance._state.adding:
            try:  # the service's rule (one place), shown as a form error
                services.source_changes(
                    self.instance.pk, source.pk if source is not None else None, mode=self.mode
                )
            except vault.LinkedToNsfw as error:
                raise forms.ValidationError(error.public_message) from None
        return source


@admin.register(Film)
class FilmAdmin(ArcsAdminMixin, EntryAdminMixin, AdminBase):
    form = FilmForm
    list_display = ["primary_name", "format", "style", "status_label", "year"]
    list_filter = ["format", "style", StatusFilter, AdaptedFilter, SourceFilter]
    readonly_fields = ["marked_episodes", "ai_summaries", "episodes", "credits"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Film]:
        # Live films with their primary name in one query; trashed ones are in the trash.
        return selectors.list_film(mode=request_mode(request))

    @admin.display(description="trạng thái", ordering="status")
    def status_label(self, obj: Film) -> str:
        return STATUS_LABELS.get(obj.status, "—")

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> Film | None:
        film: Film | None = super().get_object(request, object_id, from_field)
        if film is not None:  # read here, where the request (and so the mode) is known
            mode = request_mode(request)
            setattr(film, MARKED_EPISODES_ATTR, selectors.marked_episodes(film.pk, mode=mode))
            setattr(film, SEASONS_ATTR, selectors.episodes_by_season(film.pk, mode=mode))
            setattr(film, CREDITS_ATTR, selectors_people.list_credits(film.pk, mode=mode))
        return film

    @admin.display(description="Tập hay")
    def marked_episodes(self, obj: Film) -> SafeString | str:
        items: list[Episode] = getattr(obj, MARKED_EPISODES_ATTR, [])
        if not items:
            return "—"
        lines = (
            (
                reverse("admin:film_episode_change", args=[episode.pk]),
                marked_part_line(show_episode(episode.season, episode.number), episode),
            )
            for episode in items
        )
        return format_html_join("", '<p><a href="{}">{}</a></p>', lines)

    @admin.display(description="Tóm tắt bằng AI")
    def ai_summaries(self, obj: Film) -> SafeString:
        return format_html(
            '<a href="{}">Tóm tắt bằng AI</a>', reverse("summaries:page", args=[obj.pk])
        )

    @admin.display(description="Tập")
    def episodes(self, obj: Film) -> SafeString:
        seasons: Sequence[selectors.SeasonSummary] = getattr(obj, SEASONS_ATTR, ())
        lines = (
            (
                f"Mùa {s.season}: {s.episodes} tập · {s.noted} có ghi chép"
                if s.noted
                else f"Mùa {s.season}: {s.episodes} tập",
            )
            for s in seasons
        )
        listed = format_html_join("", "<p>{}</p>", lines) or format_html("<p>{}</p>", "—")
        view_url = reverse("admin:film_episode_changelist") + f"?film={obj.pk}"
        add_url = reverse("admin:film_episode_add") + f"?film={obj.pk}"
        return format_html(
            '{}<p><a href="{}">Xem</a> · <a href="{}">Thêm tập</a></p>',
            listed,
            view_url,
            add_url,
        )

    @admin.display(description="người tham gia")
    def credits(self, obj: Film) -> SafeString:
        lines = (
            (selectors_people.ROLE_LABELS.get(c.role, c.role), c.person.name,
             f" ({c.character})" if c.character else "")
            for c in getattr(obj, CREDITS_ATTR, ())
        )  # fmt: skip
        add = reverse("admin:people_credit_add") + f"?work={obj.pk}"
        listed = format_html_join("", "<p>{}: {}{}</p>", lines)
        return format_html('{}<p><a href="{}">Thêm người tham gia</a></p>', listed, add)

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField[Any]:
        if db_field.name == "adapted_from":  # a story this mode sees, picked by name
            stories = selectors_fiction.list_fiction(mode=request_mode(request))
            return cast(
                EntryChoiceField,
                db_field.formfield(form_class=EntryChoiceField, queryset=stories, **kwargs),
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)  # type: ignore[return-value]  # django-stubs returns Optional

    def get_fields(self, request: HttpRequest, obj: Film | None = None) -> tuple[str, ...]:
        if obj is None:
            return ("name", *FORM_FIELDS)
        return (
            *FORM_FIELDS[:_AFTER_REVIEW],
            "marked_episodes",
            *FORM_FIELDS[_AFTER_REVIEW:],
            "arcs",
            "ai_summaries",
            "episodes",
            "credits",
        )

    def save_model(self, request: HttpRequest, obj: Film, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        values = {key: data.get(key) for key in (*FILM_FIELDS, *WORK_FIELD_ORDER)}
        for key in ("country", "original_language", "adapted_from"):  # the services take ids
            values[key] = values[key].pk if values[key] is not None else None
        if change:
            changes = {key: values[key] for key in form.changed_data if key in values}
            saved = services.update_film(obj.pk, mode=mode, now=now, changes=changes)
            self.save_nsfw(request, obj, form)
        else:
            saved = services.create_film(
                mode=mode,
                now=now,
                names=[vault.NewName(data["name"], NameLanguage.VI)],
                format=values["format"],
                style=values["style"],
                adapted_from=values["adapted_from"],
                nsfw=data.get("nsfw", False),
                work=vault.work_data(values),
            )
        obj.pk = saved.pk
