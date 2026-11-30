"""People admin (PRIVATE-mode tool). Every write goes through the services: people's own
for people and relationships, vault's for sensitivity and the trash (hard rule 4)."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any
from uuid import UUID

from django import forms
from django.contrib import admin
from django.db.models import ForeignKey, QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils.html import format_html_join

from apps.people import selectors, services
from apps.people.models import (
    FOLLOW_TEXT_MAX_LENGTH,
    Account,
    FollowDecision,
    FollowStatus,
    Person,
    PersonRole,
    Platform,
    Relationship,
    RelationshipKind,
)
from apps.vault import services as vault
from apps.vault.admin_kit import SENSITIVITY_FIELDS, EntryAdminMixin, NamedEntryForm
from apps.vault.models import NAME_MAX_LENGTH, NameLanguage
from apps.vault.selectors import PRIMARY_NAME
from shared.privacy import PrivacyMode, request_mode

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
FORM_FIELDS = [*PERSON_FIELDS, *SENSITIVITY_FIELDS]
RELATIONSHIPS_ATTR = "pv_relationships"  # set by `get_object`, read by `relationships`
ACCOUNTS_ATTR = "pv_accounts"  # set by `get_object`, read by `accounts`


class PersonForm(NamedEntryForm):
    class Meta:
        model = Person
        fields = FORM_FIELDS

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        try:  # the service's birthday rule (one place), shown as a form error
            services.check_birthday(
                year=data.get("birth_year"),
                month=data.get("birth_month"),
                day=data.get("birth_day"),
            )
        except services.InvalidPersonValue:
            raise forms.ValidationError("Sinh nhật cần có ngày và tháng có thật.") from None
        return data


@admin.register(Person)
class PersonAdmin(EntryAdminMixin, PersonAdminBase):
    form = PersonForm
    list_display = ["primary_name", "role", "country", "birth_year"]
    list_select_related = ["country"]
    list_filter = ["role"]
    readonly_fields = ["relationships", "accounts"]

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

    def get_fields(self, request: HttpRequest, obj: Person | None = None) -> tuple[str, ...]:
        return (
            ("name", *FORM_FIELDS) if obj is None else (*FORM_FIELDS, "relationships", "accounts")
        )

    def save_model(self, request: HttpRequest, obj: Person, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        values = {key: data.get(key) for key in PERSON_FIELDS}
        values["country"] = values["country"].pk if values["country"] is not None else None
        for key in ("gender", "note"):
            values[key] = values[key] or ""
        if change:
            changes = {key: values[key] for key in form.changed_data if key in values}
            saved = services.update_person(obj.pk, mode=mode, now=now, changes=changes)
            self.save_sensitivity(request, obj, form)
        else:
            details = {k: v for k, v in values.items() if k not in ("role", "country")}
            saved = services.create_person(
                mode=mode,
                now=now,
                names=[vault.NewName(data["name"], NameLanguage.VI)],
                role=PersonRole(values["role"]),
                details=services.PersonDetails(country_id=values["country"], **details),
                nsfw=data["nsfw"],
                sensitivity_override=data.get("sensitivity_override") or None,
            )
        obj.pk = saved.pk


class PersonChoiceField(forms.ModelChoiceField):  # type: ignore[type-arg]
    def label_from_instance(self, obj: Any) -> str:
        return getattr(obj, PRIMARY_NAME, None) or "—"  # by name; `__str__` is the id only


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


@admin.register(Relationship)
class RelationshipAdmin(RelationshipAdminBase):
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
        return PersonChoiceField(**kwargs)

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

    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        return [str(obj) for obj in objs], {}, set(), []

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


# --- accounts and platforms (slice 2) ----------------------------------------------------

if TYPE_CHECKING:
    AccountAdminBase = admin.ModelAdmin[Account]
    PlatformAdminBase = admin.ModelAdmin[Platform]
else:
    AccountAdminBase = PlatformAdminBase = admin.ModelAdmin

ACCOUNT_FIELDS = ("platform", "handle", "external_id", "url", "person", "note")
NEW_DECISION_FIELDS = ("new_status", "new_decided_on", "new_reason", "new_seen_at")
DECISIONS_ATTR = "pv_decisions"  # set by `get_object`, read by `decisions`
ACCOUNT_FORM_FIELDS = [
    "platform", "handle", "external_id", "url", "holder", "note", *SENSITIVITY_FIELDS,
]  # fmt: skip


class PlatformChoiceField(forms.ModelChoiceField):  # type: ignore[type-arg]
    def label_from_instance(self, obj: Any) -> str:
        return str(obj.name)  # by name; `__str__` is the id only


class AccountForm(NamedEntryForm):
    class Meta:
        model = Account
        fields = ACCOUNT_FORM_FIELDS
        labels = {"holder": "người"}
        # Handles and ids are names too: kept out of the browser's autofill.
        widgets = {
            "handle": forms.TextInput(attrs={"autocomplete": "off"}),
            "external_id": forms.TextInput(attrs={"autocomplete": "off"}),
            "url": forms.TextInput(attrs={"autocomplete": "off"}),  # a profile link names it
        }

    # A new follow decision, saved through the service when a status is chosen.
    new_status = forms.ChoiceField(
        choices=[("", "---------"), *FollowStatus.choices], required=False,
        label="quyết định mới",
    )  # fmt: skip
    new_decided_on = forms.DateField(required=False, label="ngày", help_text="Trống: hôm nay.")
    new_reason = forms.CharField(max_length=FOLLOW_TEXT_MAX_LENGTH, required=False, label="lý do")
    new_seen_at = forms.CharField(
        max_length=FOLLOW_TEXT_MAX_LENGTH, required=False, label="nơi thấy"
    )

    def new_decision(self) -> services.DecisionData | None:
        data = self.cleaned_data
        if not data.get("new_status"):
            return None
        return services.DecisionData(
            status=data["new_status"],
            decided_on=data.get("new_decided_on"),
            reason=data.get("new_reason") or "",
            seen_at=data.get("new_seen_at") or "",
        )

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        decision = self.new_decision()
        if decision is not None:
            try:  # the service's decision rule (one place), shown as a form error
                services.check_decision(decision, now=vault.clock.now())
            except services.InvalidDecision:
                raise forms.ValidationError("Ngày quyết định không được sau hôm nay.") from None
        identity = services.AccountIdentity(
            handle=data.get("handle") or "",
            external_id=data.get("external_id") or None,
            url=data.get("url") or "",
        )
        try:  # the service's identity rule (one place), shown as a form error
            services.check_identity(identity)
        except services.InvalidAccountValue:
            raise forms.ValidationError(
                "Cần ít nhất một trong handle, ID, link; link bắt đầu bằng http:// hoặc https://."
            ) from None
        return data


MATCHED_BY_LABELS = {
    selectors.MatchedBy.LINK: "link",
    selectors.MatchedBy.HANDLE: "handle",
    selectors.MatchedBy.ID: "ID",
    selectors.MatchedBy.NAME: "tên",
    selectors.MatchedBy.SIMILAR_NAME: "tên gần giống",
}
NO_AUTOFILL = {"autocomplete": "off"}  # pasted names and handles: not kept by the browser


def _platform_choices(platforms: list[Platform]) -> list[tuple[str, str]]:
    return [(str(p.pk), p.name) for p in platforms]


def _initial(prefill: selectors.Prefill) -> dict[str, object]:
    return {
        "name": prefill.name or "",
        "platform": str(prefill.platform_id) if prefill.platform_id else "",
        "handle": prefill.handle or "",
        "external_id": prefill.external_id or "",
        "url": prefill.url or "",
    }


def _set_choices(form: forms.Form, choices: list[tuple[str, str]]) -> None:
    field = form.fields["platform"]
    assert isinstance(field, forms.ChoiceField)  # noqa: S101 - declared as one just above
    field.choices = choices


class CheckForm(forms.Form):
    text = forms.CharField(
        max_length=500, label="dán link, @handle, ID hoặc tên",
        widget=forms.TextInput(attrs=NO_AUTOFILL),
    )  # fmt: skip
    platform = forms.ChoiceField(required=False, label="nền tảng")

    def __init__(self, *args: Any, platforms: list[Platform], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _set_choices(self, [("", "(đoán từ link)"), *_platform_choices(platforms)])


class QuickAddForm(forms.Form):
    """The prefilled "Thêm" form: an account with its first decision, in one step."""

    name = forms.CharField(max_length=500, label="tên", widget=forms.TextInput(attrs=NO_AUTOFILL))
    platform = forms.ChoiceField(label="nền tảng")
    handle = forms.CharField(
        required=False, label="handle", widget=forms.TextInput(attrs=NO_AUTOFILL)
    )
    external_id = forms.CharField(
        required=False, label="ID", widget=forms.TextInput(attrs=NO_AUTOFILL)
    )
    url = forms.CharField(required=False, label="link", widget=forms.TextInput(attrs=NO_AUTOFILL))
    status = forms.ChoiceField(
        required=False, label="quyết định", choices=[("", "---------"), *FollowStatus.choices]
    )
    reason = forms.CharField(
        required=False, label="lý do", widget=forms.TextInput(attrs=NO_AUTOFILL)
    )
    seen_at = forms.CharField(
        required=False, label="nơi thấy", widget=forms.TextInput(attrs=NO_AUTOFILL)
    )

    def __init__(self, *args: Any, platforms: list[Platform], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _set_choices(self, _platform_choices(platforms))

    def _identity(self) -> services.AccountIdentity:
        data = self.cleaned_data
        return services.AccountIdentity(
            handle=data.get("handle") or "",
            external_id=data.get("external_id") or None,
            url=data.get("url") or "",
        )

    def _decision(self) -> services.DecisionData | None:
        data = self.cleaned_data
        if not data.get("status"):
            return None
        return services.DecisionData(
            status=data["status"],
            reason=data.get("reason") or "",
            seen_at=data.get("seen_at") or "",
        )

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        try:  # the services' rules (one place), shown as form errors
            services.check_identity(self._identity())
            decision = self._decision()
            if decision is not None:
                services.check_decision(decision, now=vault.clock.now())
        except services.InvalidAccountValue, services.InvalidDecision:
            raise forms.ValidationError(
                "Cần ít nhất một trong handle, ID, link (http:// hoặc https://); lý do và nơi "
                "thấy tối đa 500 ký tự."
            ) from None
        if (
            vault.normalized_if_valid(data.get("name", "").strip(), max_length=NAME_MAX_LENGTH)
            is None
        ):
            raise forms.ValidationError("Tên cần có chữ hoặc số.")
        return data

    def save(self, *, mode: PrivacyMode) -> Account:
        data = self.cleaned_data
        return services.create_account(
            mode=mode,
            now=vault.clock.now(),
            names=[vault.NewName(data["name"].strip(), NameLanguage.VI)],
            platform_id=UUID(data["platform"]),
            identity=self._identity(),
            decision=self._decision(),
        )


@admin.register(Account)
class AccountAdmin(EntryAdminMixin, AccountAdminBase):
    form = AccountForm
    list_display = ["primary_name", "platform_name", "handle", "current_decision"]
    readonly_fields = ["decisions"]
    change_list_template = "people/account_change_list.html"  # a "Kiểm tra nhanh" link

    def get_urls(self) -> list[Any]:
        check = path("check/", self.admin_site.admin_view(self.check_view), name="people_check")
        return [check, *super().get_urls()]

    def check_view(self, request: HttpRequest) -> HttpResponse:
        """The quick check (docs/modules/people.md → Slice 4): paste, see, add."""
        mode = request_mode(request)
        platforms = selectors.list_platforms(mode=mode)
        check_form, add_form, result = CheckForm(platforms=platforms), None, None
        if request.method == "POST" and "add" in request.POST:
            add_form = QuickAddForm(request.POST, platforms=platforms)
            if add_form.is_valid():
                try:
                    account = add_form.save(mode=mode)
                except services.AccountExists:
                    add_form.add_error(None, "Nền tảng này đã có tài khoản với ID này.")
                except services.HiddenAccountExists as clash:
                    add_form.add_error(None, clash.public_message)  # the fixed private text
                else:
                    url = reverse("admin:people_account_change", args=[account.pk])
                    return HttpResponseRedirect(url)
        elif request.method == "POST":
            check_form = CheckForm(request.POST, platforms=platforms)
            if check_form.is_valid():
                result = selectors.check_account(
                    check_form.cleaned_data["text"],
                    mode=mode,
                    platform_id=check_form.cleaned_data["platform"] or None,
                )
                if result.prefill is not None:
                    add_form = QuickAddForm(initial=_initial(result.prefill), platforms=platforms)
        labels = dict(FollowStatus.choices)
        context = {
            **self.admin_site.each_context(request),
            "title": "Kiểm tra nhanh",
            "check_form": check_form,
            "add_form": add_form,
            "result": result,
            "matches": [
                (
                    m,
                    MATCHED_BY_LABELS[m.matched_by],
                    labels.get(m.status or "", ""),
                    reverse("admin:people_account_change", args=[m.account_id]),
                )
                for m in (result.matches if result else [])
            ],
        }
        return TemplateResponse(request, "people/quick_check.html", context)

    @admin.display(description="quyết định")
    def current_decision(self, obj: Account) -> str:
        status = getattr(obj, selectors.ACCOUNT_STATUS, None) or ""
        return dict(FollowStatus.choices).get(status, "—")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Account]:
        return selectors.list_accounts(mode=request_mode(request))

    @admin.display(description="nền tảng")
    def platform_name(self, obj: Account) -> str:
        return obj.platform.name

    def formfield_for_foreignkey(
        self, db_field: ForeignKey[Any, Any], request: HttpRequest, **kwargs: Any
    ) -> forms.ModelChoiceField[Any]:
        mode = request_mode(request)
        if db_field.name == "platform":
            kwargs["queryset"] = Platform.objects.filter(
                pk__in=[p.pk for p in selectors.list_platforms(mode=mode)]
            )
            return PlatformChoiceField(**kwargs)
        kwargs["queryset"] = selectors.list_people(mode=mode)
        return PersonChoiceField(required=False, **kwargs)

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> Account | None:
        account = super().get_object(request, object_id, from_field)
        if account is not None:  # read here, where the request (and so the mode) is known
            history = selectors.list_decisions(account.pk, mode=request_mode(request))
            setattr(account, DECISIONS_ATTR, list(history))
        return account

    @admin.display(description="lịch sử follow")
    def decisions(self, obj: Account) -> SafeString | str:
        labels = dict(FollowStatus.choices)
        lines = (
            (d.decided_on.strftime("%d/%m/%Y"), labels.get(d.status, d.status), d.reason, d.seen_at)
            for d in getattr(obj, DECISIONS_ATTR, ())
        )
        return format_html_join("", "<p>{}: {} — {} {}</p>", lines) or "—"

    def get_fields(self, request: HttpRequest, obj: Account | None = None) -> tuple[str, ...]:
        if obj is None:
            return ("name", *ACCOUNT_FORM_FIELDS, *NEW_DECISION_FIELDS)
        return (*ACCOUNT_FORM_FIELDS, "decisions", *NEW_DECISION_FIELDS)

    def save_model(self, request: HttpRequest, obj: Account, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        values = {
            "platform": data["platform"].pk,
            "handle": data.get("handle") or "",
            "external_id": data.get("external_id") or None,
            "url": data.get("url") or "",
            "person": data["holder"].pk if data.get("holder") else None,
            "note": data.get("note") or "",
        }
        if change:
            changes = {
                key: values[key]
                for key in ACCOUNT_FIELDS
                if ("holder" if key == "person" else key) in form.changed_data
            }
            saved = services.update_account(obj.pk, mode=mode, now=now, changes=changes)
            self.save_sensitivity(request, obj, form)
            decision = form.new_decision()
            if decision is not None:
                services.add_decision(saved.pk, mode=mode, now=now, **vars(decision))
        else:
            saved = services.create_account(
                mode=mode,
                now=now,
                names=[vault.NewName(data["name"], NameLanguage.VI)],
                platform_id=values["platform"],
                identity=services.AccountIdentity(
                    handle=values["handle"], external_id=values["external_id"], url=values["url"]
                ),
                person_id=values["person"],
                note=values["note"],
                nsfw=data["nsfw"],
                sensitivity_override=data.get("sensitivity_override") or None,
                decision=form.new_decision(),
            )
        obj.pk = saved.pk


class PlatformForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = Platform
        fields = ["name"]
        help_texts = {
            "name": "Nền tảng có sẵn luôn hiện ở chế độ công khai; nền tảng bạn thêm chỉ hiện "
            "khi có tài khoản công khai dùng nó."
        }

    def clean_name(self) -> str:
        exclude = None if self.instance._state.adding else self.instance.pk
        try:  # the service's name rules (one place), shown as form errors
            return services.check_platform_name(self.cleaned_data["name"], exclude=exclude)
        except services.InvalidPlatformName:
            raise forms.ValidationError("Tên cần có chữ hoặc số, tối đa 50 ký tự.") from None
        except services.DuplicatePlatformName:
            raise forms.ValidationError("Đã có nền tảng tên này.") from None


@admin.register(Platform)
class PlatformAdmin(PlatformAdminBase):
    form = PlatformForm
    list_display = ["name", "seeded"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Platform]:
        ids = [p.pk for p in selectors.list_platforms(mode=request_mode(request))]
        return Platform.objects.filter(pk__in=ids)

    def has_delete_permission(self, request: HttpRequest, obj: Platform | None = None) -> bool:
        return False  # seeded platforms and platforms with accounts are never deleted

    def save_model(self, request: HttpRequest, obj: Platform, form: Any, change: bool) -> None:
        mode, name = request_mode(request), form.cleaned_data["name"]
        if change:
            saved = services.rename_platform(obj.pk, mode=mode, name=name)
        else:
            saved = services.create_platform(mode=mode, name=name)
        obj.pk = saved.pk


# --- follow decisions (slice 3) -----------------------------------------------------------

if TYPE_CHECKING:
    DecisionAdminBase = admin.ModelAdmin[FollowDecision]
    DecisionFormBase = forms.ModelForm[FollowDecision]
else:
    DecisionAdminBase = admin.ModelAdmin
    DecisionFormBase = forms.ModelForm


class FollowDecisionForm(DecisionFormBase):
    class Meta:
        model = FollowDecision
        fields = ["status", "decided_on", "reason", "seen_at"]

    def clean(self) -> dict[str, Any]:
        data: dict[str, Any] = super().clean() or {}
        if not data.get("status"):
            return data  # the status field shows its own error; the date rule needs one
        decision = services.DecisionData(
            status=data["status"],
            decided_on=data.get("decided_on"),
            reason=data.get("reason") or "",
            seen_at=data.get("seen_at") or "",
        )
        try:  # the service's decision rule (one place), shown as a form error
            services.check_decision(decision, now=vault.clock.now())
        except services.InvalidDecision:
            raise forms.ValidationError("Ngày quyết định không được sau hôm nay.") from None
        return data


@admin.register(FollowDecision)
class FollowDecisionAdmin(DecisionAdminBase):
    """Fix or remove a decision; new ones are added on the account page."""

    form = FollowDecisionForm
    list_display = ["account_name", "status", "decided_on"]
    list_filter = ["status"]
    fields = ["status", "decided_on", "reason", "seen_at"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[FollowDecision]:
        return selectors.list_decision_rows(mode=request_mode(request))

    @admin.display(description="tài khoản")
    def account_name(self, obj: FollowDecision) -> str:
        return getattr(obj, selectors.DECISION_ACCOUNT_NAME, None) or "—"

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def save_model(
        self, request: HttpRequest, obj: FollowDecision, form: Any, change: bool
    ) -> None:
        changes = {
            key: form.cleaned_data[key]
            for key in form.changed_data
            if key in services.DECISION_FIELDS
        }
        services.update_decision(
            obj.pk, mode=request_mode(request), now=vault.clock.now(), changes=changes
        )

    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        return [str(obj) for obj in objs], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: FollowDecision) -> None:
        services.remove_decision(obj.pk, mode=request_mode(request), now=vault.clock.now())

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[FollowDecision]) -> None:
        for decision in queryset:
            services.remove_decision(decision.pk, mode=request_mode(request), now=vault.clock.now())
