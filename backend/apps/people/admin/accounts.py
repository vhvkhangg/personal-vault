"""Admin for accounts, platforms and the quick check; writes through the services."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, cast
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
    ACCOUNT_IDENTITY_MESSAGE,
    DECISION_DATE_MESSAGE,
    FOLLOW_TEXT_MAX_LENGTH,
    Account,
    FollowStatus,
    Platform,
)
from apps.vault import services as vault
from apps.vault.admin_kit import (
    DateBox,
    EntryAdminMixin,
    EntryChoiceField,
    NamedEntryForm,
    StaleFormMixin,
)
from apps.vault.models import NAME_MAX_LENGTH, NameLanguage
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    from django.utils.safestring import SafeString


if TYPE_CHECKING:
    AccountAdminBase = admin.ModelAdmin[Account]
    PlatformAdminBase = admin.ModelAdmin[Platform]
else:
    AccountAdminBase = PlatformAdminBase = admin.ModelAdmin

ACCOUNT_FIELDS = ("platform", "handle", "external_id", "url", "person", "note")
NEW_DECISION_FIELDS = ("new_status", "new_decided_on", "new_reason", "new_seen_at")
DECISIONS_ATTR = "pv_decisions"  # set by `get_object`, read by `decisions`
ACCOUNT_FORM_FIELDS = ["platform", "handle", "external_id", "url", "holder", "note"]


class PlatformChoiceField(forms.ModelChoiceField):  # type: ignore[type-arg]
    def label_from_instance(self, obj: Any) -> str:
        return str(obj.name)  # by name; `__str__` is the id only


class AccountForm(NamedEntryForm):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._set_name_example("Kênh nấu ăn của Mai")
        if not self.instance._state.adding:  # a holder this mode hides starts as none
            self.initial["holder"] = getattr(self.instance, selectors.ACCOUNT_PERSON, None)

    class Meta:
        model = Account
        fields = ACCOUNT_FORM_FIELDS
        # Handles and ids are names too: kept out of the browser's autofill.
        widgets = {
            "handle": forms.TextInput(attrs={"autocomplete": "off"}),
            "external_id": forms.TextInput(attrs={"autocomplete": "off"}),
            "url": forms.TextInput(attrs={"autocomplete": "off"}),  # a profile link names it
        }

    # A new follow decision, saved through the service when a status is chosen.
    new_status = forms.ChoiceField(
        choices=[("", "---------"), *FollowStatus.choices], required=False,
        label="Quyết định mới",
    )  # fmt: skip
    new_decided_on = forms.DateField(
        required=False, label="Ngày", widget=DateBox,
        help_text="Ví dụ: 29/12/2026. Trống: hôm nay.",
    )  # fmt: skip
    new_reason = forms.CharField(max_length=FOLLOW_TEXT_MAX_LENGTH, required=False, label="Lý do")
    new_seen_at = forms.CharField(
        max_length=FOLLOW_TEXT_MAX_LENGTH, required=False, label="Nơi thấy"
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
        """The services' rules (one place), shown as form errors. Every check runs whatever
        the others found: an error left out here would let the database rule answer about a
        hidden account in its own words."""
        data: dict[str, Any] = super().clean() or {}
        decision = self.new_decision()
        if decision is not None:
            try:
                services.check_decision(decision, now=vault.clock.now())
            except services.InvalidDecision:
                self.add_error(None, DECISION_DATE_MESSAGE)
        identity = services.AccountIdentity(
            handle=data.get("handle") or "",
            external_id=data.get("external_id") or None,
            url=data.get("url") or "",
        )
        try:
            identity = services.check_identity(identity)
        except services.InvalidAccountValue:
            self.add_error(None, ACCOUNT_IDENTITY_MESSAGE)
        if data.get("platform") is not None:
            try:
                services.refuse_clash(
                    data["platform"], identity.external_id,
                    mode=self.mode, exclude=self.instance.pk,
                )  # fmt: skip
            except (services.AccountExists, services.HiddenAccountExists) as error:
                self.add_error("external_id", error.public_message)
        return data

    def clean_holder(self) -> Any:
        holder = self.cleaned_data["holder"]
        if not self.instance._state.adding:
            try:  # the service's rule (one place), shown as a form error
                services.holder_changes(
                    self.instance.pk, holder.pk if holder is not None else None, mode=self.mode
                )
            except vault.LinkedToNsfw as error:
                raise forms.ValidationError(error.public_message) from None
        return holder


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
        max_length=500, label="Dán link, @handle, ID hoặc tên",
        widget=forms.TextInput(attrs=NO_AUTOFILL),
    )  # fmt: skip
    platform = forms.ChoiceField(required=False, label="Nền tảng")

    def __init__(self, *args: Any, platforms: list[Platform], **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _set_choices(self, [("", "(đoán từ link)"), *_platform_choices(platforms)])


class QuickAddForm(forms.Form):
    """The prefilled "Thêm" form: an account with its first decision, in one step."""

    name = forms.CharField(max_length=500, label="Tên", widget=forms.TextInput(attrs=NO_AUTOFILL))
    platform = forms.ChoiceField(label="Nền tảng")
    handle = forms.CharField(
        required=False, label="Handle", widget=forms.TextInput(attrs=NO_AUTOFILL)
    )
    external_id = forms.CharField(
        required=False, label="ID", widget=forms.TextInput(attrs=NO_AUTOFILL)
    )
    url = forms.CharField(required=False, label="Link", widget=forms.TextInput(attrs=NO_AUTOFILL))
    status = forms.ChoiceField(
        required=False, label="Quyết định", choices=[("", "---------"), *FollowStatus.choices]
    )
    reason = forms.CharField(
        required=False, label="Lý do", widget=forms.TextInput(attrs=NO_AUTOFILL)
    )
    seen_at = forms.CharField(
        required=False, label="Nơi thấy", widget=forms.TextInput(attrs=NO_AUTOFILL)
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
        except (services.InvalidAccountValue, services.InvalidDecision) as error:
            raise forms.ValidationError(error.public_message) from None
        if (
            vault.normalized_if_valid(data.get("name", "").strip(), max_length=NAME_MAX_LENGTH)
            is None
        ):
            raise forms.ValidationError(vault.InvalidName.public_message)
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
                    add_form.add_error(None, services.AccountExists.public_message)
                except services.HiddenAccountExists as clash:
                    add_form.add_error(None, clash.public_message)  # the fixed dedup text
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
        form_class: type[forms.ModelChoiceField[Any]]
        if db_field.name == "platform":
            kwargs["queryset"] = Platform.objects.filter(
                pk__in=[p.pk for p in selectors.list_platforms(mode=mode)]
            )
            form_class = PlatformChoiceField
        else:
            kwargs["queryset"] = selectors.list_people(mode=mode).prefetch_related(None)
            form_class = EntryChoiceField
        return cast(
            PlatformChoiceField | EntryChoiceField,
            db_field.formfield(form_class=form_class, **kwargs),
        )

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
            self.save_nsfw(request, obj, form)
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
                nsfw=data.get("nsfw", False),
                decision=form.new_decision(),
            )
        obj.pk = saved.pk


class PlatformForm(forms.ModelForm):  # type: ignore[type-arg]
    class Meta:
        model = Platform
        fields = ["name"]

    def clean_name(self) -> str:
        exclude = None if self.instance._state.adding else self.instance.pk
        try:  # the service's name rules (one place), shown as form errors
            return services.check_platform_name(self.cleaned_data["name"], exclude=exclude)
        except services.InvalidPlatformName:
            raise forms.ValidationError(services.InvalidPlatformName.public_message) from None
        except services.DuplicatePlatformName:
            raise forms.ValidationError(services.DuplicatePlatformName.public_message) from None


@admin.register(Platform)
class PlatformAdmin(StaleFormMixin, PlatformAdminBase):
    form = PlatformForm
    list_display = ["name", "seeded"]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Platform]:
        ids = [p.pk for p in selectors.list_platforms(mode=request_mode(request))]
        return Platform.objects.filter(pk__in=ids)

    def record_name(self, obj: Platform) -> str:
        return obj.name

    def has_delete_permission(self, request: HttpRequest, obj: Platform | None = None) -> bool:
        return False  # seeded platforms and platforms with accounts are never deleted

    def save_model(self, request: HttpRequest, obj: Platform, form: Any, change: bool) -> None:
        mode, name = request_mode(request), form.cleaned_data["name"]
        if change:
            saved = services.rename_platform(obj.pk, mode=mode, name=name)
        else:
            saved = services.create_platform(name=name)
        obj.pk = saved.pk
