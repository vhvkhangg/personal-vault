"""Episode admin. Every write goes through `film.services` (AGENTS.md hard rule 4),
with stale-form and stale-delete protection; the add page adds a range, the change page
edits one episode, and saving or deleting returns to the owning film."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar, cast
from uuid import UUID

from django import forms
from django.contrib import admin, messages
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect

from apps.film import selectors, services
from apps.film.models import (
    EPISODE_NUMBER_HELP,
    EPISODE_NUMBER_MAX,
    EPISODE_NUMBERS_FROM_ONE_MESSAGE,
    EPISODE_RANGE_MESSAGE,
    EPISODE_SEASON_HELP,
    EPISODE_TITLE_HELP,
    EPISODE_TO_HELP,
    NO_NEW_EPISODES_MESSAGE,
    Episode,
)
from apps.vault.admin_kit import EntryChoiceField
from apps.vault.admin_parts import (
    WorkFilter,
    WorkPartAdminMixin,
    WorkPartFormMixin,
    part_changes_from_form,
)
from shared.privacy import PrivacyMode, request_mode
from shared.work_place import show_episode

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    EpisodeAdminBase = admin.ModelAdmin[Episode]
    EpisodeFormBase = forms.ModelForm[Episode]
else:
    EpisodeAdminBase = admin.ModelAdmin
    EpisodeFormBase = forms.ModelForm

_NO_AUTOFILL = {"autocomplete": "off"}
_ADDED_EPISODES_ATTR = "_pv_added_episodes"


class FilmFilter(WorkFilter):
    """Episodes of one film (the film page links here with `?film=<id>`)."""

    title = "phim"
    parameter_name = "film"
    selected_label = "Phim đang chọn"
    field_id = "film_id"


class EpisodeRangeForm(EpisodeFormBase):
    """Add a range of episodes to a film (`Đến tập` empty adds one episode)."""

    mode = PrivacyMode.PUBLIC  # set per request by `FormModeMixin.get_form` (fail-closed)

    season = forms.IntegerField(
        label="Mùa",
        initial=1,
        help_text=EPISODE_SEASON_HELP,
        widget=forms.NumberInput(attrs=_NO_AUTOFILL),
        error_messages={"required": EPISODE_RANGE_MESSAGE, "invalid": EPISODE_RANGE_MESSAGE},
    )
    first = forms.IntegerField(
        label="Từ tập",
        help_text="Ví dụ: 1.",
        widget=forms.NumberInput(attrs=_NO_AUTOFILL),
        error_messages={"required": EPISODE_RANGE_MESSAGE, "invalid": EPISODE_RANGE_MESSAGE},
    )
    last = forms.IntegerField(
        label="Đến tập",
        required=False,
        help_text=EPISODE_TO_HELP,
        widget=forms.NumberInput(attrs=_NO_AUTOFILL),
        error_messages={"invalid": EPISODE_RANGE_MESSAGE},
    )

    class Meta:
        model = Episode
        fields = ("film", "season")

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        if all(field not in self.errors for field in ("season", "first", "last")):
            season = data.get("season")
            first = data.get("first")
            last = first if data.get("last") is None else data["last"]
            if season is not None and first is not None:
                try:
                    _, _, checked_last = services.check_episode_range(season, first, last)
                except services.InvalidEpisodeRange as error:
                    raise forms.ValidationError(error.public_message) from None
                data["last"] = checked_last
        return data

    def _post_clean(self) -> None:
        # `save_model` creates the episodes through `add_episodes`; `self.instance` has no number.
        return


class EpisodeForm(WorkPartFormMixin, EpisodeFormBase):
    """Edit one episode: season, number, title, mark, note and summary."""

    mark_off_error = services.EpisodeNoteNeedsMark

    season = forms.IntegerField(
        label="Mùa",
        help_text=EPISODE_SEASON_HELP,
        widget=forms.NumberInput(attrs=_NO_AUTOFILL),
        error_messages={
            "required": EPISODE_NUMBERS_FROM_ONE_MESSAGE,
            "invalid": EPISODE_NUMBERS_FROM_ONE_MESSAGE,
        },
    )
    number = forms.IntegerField(
        label="Số tập",
        help_text=EPISODE_NUMBER_HELP,
        widget=forms.NumberInput(attrs=_NO_AUTOFILL),
        error_messages={
            "required": EPISODE_NUMBERS_FROM_ONE_MESSAGE,
            "invalid": EPISODE_NUMBERS_FROM_ONE_MESSAGE,
        },
    )
    title = forms.CharField(
        label="Tên tập",
        required=False,
        help_text=EPISODE_TITLE_HELP,
        widget=forms.TextInput(attrs=_NO_AUTOFILL),
    )

    class Meta:
        model = Episode
        fields = ("season", "number", "title", "marked", "note", "summary")
        widgets: ClassVar[dict[str, Any]] = {
            "note": forms.Textarea(attrs={"rows": 3, **_NO_AUTOFILL}),
            "summary": forms.Textarea(attrs={"rows": 5, **_NO_AUTOFILL}),
        }

    def clean_season(self) -> int:
        value: int = self.cleaned_data["season"]
        if not 1 <= value <= EPISODE_NUMBER_MAX:
            raise forms.ValidationError(EPISODE_NUMBERS_FROM_ONE_MESSAGE)
        return value

    def clean_number(self) -> int:
        value: int = self.cleaned_data["number"]
        if not 1 <= value <= EPISODE_NUMBER_MAX:
            raise forms.ValidationError(EPISODE_NUMBERS_FROM_ONE_MESSAGE)
        return value

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        self.clean_part_fields(data)
        if all(field not in self.errors and field in data for field in ("season", "number")):
            try:
                services.check_episode_unique(
                    self.instance.film_id,
                    mode=self.mode,
                    season=data["season"],
                    number=data["number"],
                    exclude=self.instance.pk,
                )
            except services.DuplicateEpisode as error:
                raise forms.ValidationError(error.public_message) from None
        return data


@admin.register(Episode)
class EpisodeAdmin(WorkPartAdminMixin, EpisodeAdminBase):
    form = EpisodeForm
    add_form = EpisodeRangeForm
    work_field = "film"
    work_change_url_name = "admin:film_film_change"
    part_add_url_name = "admin:film_episode_add"
    work_name_attr = selectors.EPISODE_FILM_NAME
    list_display = ("film_name", "place_display", "title", "marked")
    list_filter = ("marked", FilmFilter)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Episode]:
        return selectors.list_episode_rows(mode=request_mode(request))

    def get_fields(self, request: HttpRequest, obj: Episode | None = None) -> tuple[str, ...]:
        if obj is None:
            return ("film", "season", "first", "last")
        return ("film_link", "season", "number", "title", "marked", "note", "summary")

    def get_readonly_fields(
        self, request: HttpRequest, obj: Episode | None = None
    ) -> tuple[str, ...]:
        return () if obj is None else ("film_link",)

    def get_form(
        self, request: HttpRequest, obj: Episode | None = None, change: bool = False, **kwargs: Any
    ) -> Any:
        if obj is None and not change:
            kwargs["form"] = self.add_form
        return super().get_form(request, obj, change=change, **kwargs)

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: Any = None,
    ) -> Any:
        if add:
            context["show_save_and_continue"] = False
        return super().render_change_form(request, context, add, change, form_url, obj)

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField[Any]:
        if db_field.name == "film":
            films = selectors.list_film(mode=request_mode(request))
            return cast(
                EntryChoiceField,
                db_field.formfield(form_class=EntryChoiceField, queryset=films, **kwargs),
            )
        return super().formfield_for_foreignkey(db_field, request, **kwargs)  # type: ignore[return-value]  # django-stubs returns Optional

    @admin.display(description="phim")
    def film_name(self, obj: Episode) -> str:
        return self.work_name(obj)

    @admin.display(description="tập")
    def place_display(self, obj: Episode) -> str:
        return show_episode(obj.season, obj.number)

    @admin.display(description="phim")
    def film_link(self, obj: Episode) -> SafeString:
        return self.work_link_html(obj)

    def save_model(self, request: HttpRequest, obj: Episode, form: Any, change: bool) -> None:
        data, mode = form.cleaned_data, request_mode(request)
        if change:
            changes = part_changes_from_form(form, obj)
            for key in ("season", "number"):
                if key in form.changed_data:
                    changes[key] = data[key]
            saved = services.update_episode(obj.pk, mode=mode, changes=changes)
            obj.pk = saved.pk
            obj.film_id = saved.film_id
        else:
            film_id = data["film"].pk
            added = services.add_episodes(
                film_id,
                mode=mode,
                season=data["season"],
                first=data["first"],
                last=data["last"],
            )
            setattr(request, _ADDED_EPISODES_ATTR, added)
            obj.film_id = film_id
            if added:
                obj.pk = added[0].pk
                obj.season = added[0].season
                obj.number = added[0].number

    def log_addition(self, request: HttpRequest, obj: Any, message: Any) -> Any:
        added: list[Episode] = getattr(request, _ADDED_EPISODES_ATTR, [])
        if not added:
            return None
        return super().log_addition(request, added[0], f"Đã thêm {len(added)} tập.")

    def response_add(
        self, request: HttpRequest, obj: Episode, post_url_continue: str | None = None
    ) -> HttpResponse:
        added: list[Episode] = getattr(request, _ADDED_EPISODES_ATTR, [])
        if added:
            self.message_user(request, f"Đã thêm {len(added)} tập.", messages.SUCCESS)
        else:
            self.message_user(request, NO_NEW_EPISODES_MESSAGE, messages.INFO)
        fallback = HttpResponseRedirect(self.work_change_url(obj.film_id))
        return self.after_save_redirect(request, obj, fallback)

    def describe_part(self, episode: Episode) -> str:
        parts = (
            self.film_name(episode),
            show_episode(episode.season, episode.number),
            episode.title,
        )
        return " · ".join(part for part in parts if part)

    def remove_part(self, part_id: UUID, *, mode: PrivacyMode) -> None:
        services.remove_episode(part_id, mode=mode)
