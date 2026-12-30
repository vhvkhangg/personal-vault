"""Admin for people and their relationships with the owner; writes through the services."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, ClassVar

from django import forms
from django.contrib import admin
from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils.html import format_html_join

from apps.people import selectors, services
from apps.people.models import (
    BIRTH_DAY_MESSAGE,
    BIRTH_MONTH_MESSAGE,
    BIRTH_YEAR_MESSAGE,
    BIRTHDAY_MESSAGE,
    Person,
    PersonRole,
    RelationshipKind,
)
from apps.vault import services as vault
from apps.vault.admin_kit import (
    EntryAdminMixin,
    NamedEntryForm,
    number_formfield,
)
from apps.vault.models import NameLanguage
from shared.privacy import request_mode

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    PersonAdminBase = admin.ModelAdmin[Person]
else:
    PersonAdminBase = admin.ModelAdmin

PERSON_FIELDS = (
    "role", "relationships", "relationship_note", "lost_contact", "gender", "birth_year",
    "birth_month", "birth_day", "country", "note",
)  # fmt: skip
ACCOUNTS_ATTR = "pv_accounts"  # set by `get_object`, read by `accounts`
WORKS_ATTR = "pv_works"  # set by `get_object`, read by `works`


class RelationshipFilter(admin.SimpleListFilter):
    title = "quan hệ với tôi"
    parameter_name = "relationship"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return list(RelationshipKind.choices)

    def queryset(self, request: HttpRequest, queryset: QuerySet[Person]) -> QuerySet[Person]:
        value = self.value()
        if value is None:
            return queryset
        if value not in RelationshipKind.values:
            return queryset.none()
        matched = selectors.list_people(mode=request_mode(request), relationship=value)
        return queryset.filter(pk__in=matched.order_by().values("pk"))


class PersonForm(NamedEntryForm):
    relationships = forms.MultipleChoiceField(
        label="Quan hệ với tôi",
        required=False,
        choices=RelationshipKind.choices,
        widget=forms.CheckboxSelectMultiple,
        help_text="Chọn một hoặc nhiều. Chọn quan hệ khác thì “Người lạ” tự bỏ.",
    )

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._set_name_example("Nguyễn Văn A")
        if self.instance._state.adding:
            self.initial.setdefault("relationships", [RelationshipKind.STRANGER])
        else:
            self.initial.setdefault(
                "relationships",
                [str(kind) for kind in selectors.relationship_kinds(self.instance)],
            )

    class Meta:
        model = Person
        fields = PERSON_FIELDS
        formfield_callback = number_formfield  # the birth boxes
        error_messages: ClassVar[dict[str, Any]] = {
            name: dict.fromkeys(("invalid", "min_value", "max_value"), message)
            for name, message in (
                ("birth_year", BIRTH_YEAR_MESSAGE),
                ("birth_month", BIRTH_MONTH_MESSAGE),
                ("birth_day", BIRTH_DAY_MESSAGE),
            )
        }

    def clean(self) -> dict[str, Any]:
        """The services' rules (one place), shown as form errors; all always run, the
        birthday's in `_post_clean`."""
        data: dict[str, Any] = super().clean() or {}
        try:  # before the database rule, whose text does not know a hidden "Chính tôi"
            services.refuse_second_me(
                data.get("role") or "", mode=self.mode, exclude=self.instance.pk
            )
        except services.OnlyOneMe as error:
            self.add_error("role", error.public_message)
        try:
            services.check_me_relationships(
                role=data.get("role") or "",
                relationships=data.get("relationships") or (),
                relationship_note=data.get("relationship_note") or "",
                lost_contact=bool(data.get("lost_contact")),
            )
        except services.MeHasNoRelationship as error:
            self.add_error(None, error.public_message)
        return data

    def _post_clean(self) -> None:
        super()._post_clean()  # type: ignore[misc]  # django-stubs omits BaseModelForm._post_clean
        # Only now has the model's own limit refused a huge month or day. A refused box says
        # why by itself, and the database rule may have said the sentence already.
        if self.has_error("birth_month") or self.has_error("birth_day"):
            return
        if BIRTHDAY_MESSAGE in self.non_field_errors():
            return
        try:
            services.check_birthday(
                year=self.cleaned_data.get("birth_year"),
                month=self.cleaned_data.get("birth_month"),
                day=self.cleaned_data.get("birth_day"),
            )
        except services.InvalidPersonValue:
            self.add_error(None, BIRTHDAY_MESSAGE)


@admin.register(Person)
class PersonAdmin(EntryAdminMixin, PersonAdminBase):
    form = PersonForm
    list_display = ["primary_name", "role", "relationship_display", "country", "birth_year"]
    list_select_related = ["country"]
    list_filter = ["role", RelationshipFilter, "lost_contact"]
    readonly_fields = ["accounts", "works"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Person]:
        # Live people with their primary name and relationships; trashed ones are in the trash.
        return selectors.list_people(mode=request_mode(request))

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> Person | None:
        person = super().get_object(request, object_id, from_field)
        if person is not None:  # read here, where the request (and so the mode) is known
            accounts = selectors.list_person_accounts(person.pk, mode=request_mode(request))
            setattr(person, ACCOUNTS_ATTR, list(accounts))
            works = selectors.list_person_works(person.pk, mode=request_mode(request))
            setattr(person, WORKS_ATTR, works)
        return person

    @admin.display(description="quan hệ với tôi", empty_value="")
    def relationship_display(self, obj: Person) -> str:
        return selectors.relationship_text(obj)

    @admin.display(description="tài khoản")
    def accounts(self, obj: Person) -> SafeString | str:
        lines = (
            (account.platform.name, account.handle or account.external_id or account.url)
            for account in getattr(obj, ACCOUNTS_ATTR, ())
        )
        return format_html_join("", "<p>{}: {}</p>", lines) or "—"

    @admin.display(description="tác phẩm")
    def works(self, obj: Person) -> SafeString | str:
        lines = (
            (selectors.WORK_KIND_LABELS.get(v.work.kind, ""), v.work.name,
             selectors.ROLE_LABELS.get(v.role, v.role), f" ({v.character})" if v.character else "")
            for v in getattr(obj, WORKS_ATTR, ())
        )  # fmt: skip
        return format_html_join("", "<p>{}: {} — {}{}</p>", lines) or "—"

    def get_fields(self, request: HttpRequest, obj: Person | None = None) -> tuple[str, ...]:
        if obj is None:
            return ("name", *PERSON_FIELDS)
        return (*PERSON_FIELDS, "accounts", "works")

    def save_model(self, request: HttpRequest, obj: Person, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        values = {key: data.get(key) for key in PERSON_FIELDS}
        values["country"] = values["country"].pk if values["country"] is not None else None
        for key in ("gender", "note", "relationship_note"):
            values[key] = values[key] or ""
        values["lost_contact"] = bool(values["lost_contact"])
        values["relationships"] = list(values["relationships"] or ())
        if change:
            changes = {key: values[key] for key in form.changed_data if key in values}
            saved = services.update_person(obj.pk, mode=mode, now=now, changes=changes)
            self.save_nsfw(request, obj, form)
        else:
            details = {k: v for k, v in values.items() if k not in ("role", "country")}
            saved = services.create_person(
                mode=mode,
                now=now,
                names=[vault.NewName(data["name"], NameLanguage.VI)],
                role=PersonRole(values["role"]),
                details=services.PersonDetails(country_id=values["country"], **details),
                nsfw=data.get("nsfw", False),
            )
        obj.pk = saved.pk
