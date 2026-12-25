"""Admin for people and relationships; writes through the services."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest
from django.utils.html import format_html_join

from apps.people import selectors, services
from apps.people.models import (
    BIRTHDAY_MESSAGE,
    Person,
    PersonRole,
    Relationship,
    RelationshipKind,
)
from apps.vault import services as vault
from apps.vault.admin_kit import (
    EntryAdminMixin,
    EntryChoiceField,
    NamedEntryForm,
    StaleDeleteMixin,
    StaleFormMixin,
)
from apps.vault.models import NameLanguage
from shared.privacy import request_mode

if TYPE_CHECKING:
    from django.utils.safestring import SafeString

    PersonAdminBase = admin.ModelAdmin[Person]
    RelationshipAdminBase = admin.ModelAdmin[Relationship]
    RelationshipFormBase = forms.ModelForm[Relationship]
else:
    PersonAdminBase = RelationshipAdminBase = admin.ModelAdmin
    RelationshipFormBase = forms.ModelForm

PERSON_FIELDS = (
    "role", "gender", "birth_year", "birth_month", "birth_day", "height_cm", "weight_kg",
    "country", "note",
)  # fmt: skip
RELATIONSHIPS_ATTR = "pv_relationships"  # set by `get_object`, read by `relationships`
ACCOUNTS_ATTR = "pv_accounts"  # set by `get_object`, read by `accounts`
WORKS_ATTR = "pv_works"  # set by `get_object`, read by `works`


class PersonForm(NamedEntryForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._set_name_example("Nguyễn Văn A")

    class Meta:
        model = Person
        fields = PERSON_FIELDS

    def clean(self) -> dict[str, Any]:
        """The services' rules (one place), shown as form errors; both always run."""
        data: dict[str, Any] = super().clean() or {}
        try:
            services.check_birthday(
                year=data.get("birth_year"),
                month=data.get("birth_month"),
                day=data.get("birth_day"),
            )
        except services.InvalidPersonValue:
            self.add_error(None, BIRTHDAY_MESSAGE)
        try:  # before the database rule, whose text does not know a hidden "Chính tôi"
            services.refuse_second_me(
                data.get("role") or "", mode=self.mode, exclude=self.instance.pk
            )
        except services.OnlyOneMe as error:
            self.add_error("role", error.public_message)
        return data


@admin.register(Person)
class PersonAdmin(EntryAdminMixin, PersonAdminBase):
    form = PersonForm
    list_display = ["primary_name", "role", "country", "birth_year"]
    list_select_related = ["country"]
    list_filter = ["role"]
    readonly_fields = ["relationships", "accounts", "works"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Person]:
        # Live people with their primary name in one query; trashed ones are in the trash.
        return selectors.list_people(mode=request_mode(request))

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> Person | None:
        person = super().get_object(request, object_id, from_field)
        if person is not None:  # read here, where the request (and so the mode) is known
            views = selectors.list_relationships(person.pk, mode=request_mode(request))
            setattr(person, RELATIONSHIPS_ATTR, views)
            accounts = selectors.list_person_accounts(person.pk, mode=request_mode(request))
            setattr(person, ACCOUNTS_ATTR, list(accounts))
            works = selectors.list_person_works(person.pk, mode=request_mode(request))
            setattr(person, WORKS_ATTR, works)
        return person

    @admin.display(description="mối quan hệ")
    def relationships(self, obj: Person) -> SafeString | str:
        labels = dict(RelationshipKind.choices)
        lines = (
            (labels.get(v.kind, v.kind), next(p.name for p in v.people if p.id != obj.pk),
             v.description, "" if v.in_contact else " · không còn liên lạc")
            for v in getattr(obj, RELATIONSHIPS_ATTR, ())
        )  # fmt: skip
        return format_html_join("", "<p>{}: {} {}{}</p>", lines) or "—"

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
        return (*PERSON_FIELDS, "relationships", "accounts", "works")

    def save_model(self, request: HttpRequest, obj: Person, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        values = {key: data.get(key) for key in PERSON_FIELDS}
        values["country"] = values["country"].pk if values["country"] is not None else None
        for key in ("gender", "note"):
            values[key] = values[key] or ""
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


class RelationshipForm(RelationshipFormBase):
    class Meta:
        model = Relationship
        fields = ["person_a", "person_b", "kind", "in_contact", "description"]

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        first, second = data.get("person_a"), data.get("person_b")
        if first is not None and second is not None and first.pk > second.pk:
            # No direction: stored with the smaller id first (a database constraint).
            data["person_a"], data["person_b"] = second, first
        return data

    def _get_validation_exclusions(self) -> set[str]:
        # The two people are read-only on edit, so Django would skip "one per pair and kind"
        # and the service's refusal would be a 500. The protected hook is not in the stubs.
        excluded: set[str] = super()._get_validation_exclusions()  # type: ignore[misc]
        return excluded if self.instance._state.adding else excluded - {"person_a", "person_b"}


@admin.register(Relationship)
class RelationshipAdmin(StaleDeleteMixin, StaleFormMixin, RelationshipAdminBase):
    form = RelationshipForm
    list_display = ["people", "kind", "in_contact"]
    list_filter = ["kind", "in_contact"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Relationship]:
        return selectors.list_relationship_rows(mode=request_mode(request))

    def get_fields(self, request: HttpRequest, obj: Relationship | None = None) -> tuple[str, ...]:
        fields = ("kind", "in_contact", "description")
        # The two people are chosen when adding; to change them, remove and add again.
        return ("person_a", "person_b", *fields) if obj is None else ("people", *fields)

    def get_readonly_fields(
        self, request: HttpRequest, obj: Relationship | None = None
    ) -> tuple[str, ...]:
        return () if obj is None else ("people",)

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField[Any]:
        kwargs["queryset"] = selectors.list_people(mode=request_mode(request))
        return EntryChoiceField(**kwargs)

    @admin.display(description="hai người")
    def people(self, obj: Relationship) -> str:
        names = (getattr(obj, selectors.NAME_A, None), getattr(obj, selectors.NAME_B, None))
        return " — ".join(name or "—" for name in names)

    def save_model(self, request: HttpRequest, obj: Relationship, form: Any, change: bool) -> None:
        data, mode = form.cleaned_data, request_mode(request)
        if change:
            changes = {
                key: data[key] for key in form.changed_data if key in services.RELATIONSHIP_FIELDS
            }
            saved = services.update_relationship(obj.pk, mode=mode, changes=changes)
        else:
            saved = services.add_relationship(
                data["person_a"].pk,
                mode=mode,
                other_id=data["person_b"].pk,
                kind=data["kind"],
                in_contact=data["in_contact"],
                description=data["description"],
            )
        obj.pk = saved.pk

    def _describe(self, relationship: Relationship) -> str:
        parts = (
            self.people(relationship),
            relationship.get_kind_display(),
            "" if relationship.in_contact else "không còn liên lạc",
            relationship.description,
        )
        return " · ".join(part for part in parts if part)

    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        return [self._describe(relationship) for relationship in objs], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: Relationship) -> None:
        services.remove_relationship(
            obj.pk,
            mode=request_mode(request),
        )

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[Relationship]) -> None:
        for relationship in queryset:
            services.remove_relationship(
                relationship.pk,
                mode=request_mode(request),
            )
