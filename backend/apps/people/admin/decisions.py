"""Admin for follow decisions; writes through the services."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING, Any, ClassVar

from django import forms
from django.contrib import admin
from django.db.models import Model, QuerySet
from django.http import HttpRequest

from apps.people import selectors, services
from apps.people.models import DECISION_DATE_MESSAGE, FollowDecision
from apps.vault import services as vault
from apps.vault.admin_kit import StaleDeleteMixin, StaleFormMixin
from shared.privacy import request_mode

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
        help_texts: ClassVar[dict[str, str]] = {
            "decided_on": "Ví dụ: 29/12/2026. Không sau hôm nay."
        }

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
            raise forms.ValidationError(DECISION_DATE_MESSAGE) from None
        return data


@admin.register(FollowDecision)
class FollowDecisionAdmin(StaleDeleteMixin, StaleFormMixin, DecisionAdminBase):
    """Fix or remove a decision; new ones are added on the account page."""

    form = FollowDecisionForm
    list_display = ["account_name", "status", "decided_on"]
    list_filter = ["status"]
    fields = ["status", "decided_on", "reason", "seen_at"]

    def stale_token_rows(self, request: HttpRequest, obj: FollowDecision) -> Iterable[Model]:
        return (obj.account,)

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

    def record_name(self, obj: FollowDecision) -> str:
        parts = (
            self.account_name(obj),
            obj.get_status_display(),
            obj.decided_on.strftime("%d/%m/%Y") if obj.decided_on else "",
        )
        return " · ".join(part for part in parts if part)

    def _describe(self, decision: FollowDecision) -> str:
        parts = (self.record_name(decision), decision.reason, decision.seen_at)
        return " · ".join(part for part in parts if part)

    def get_deleted_objects(
        self, objs: Any, request: HttpRequest
    ) -> tuple[list[str], dict[str, int], set[str], list[str]]:
        return [self._describe(decision) for decision in objs], {}, set(), []

    def delete_model(self, request: HttpRequest, obj: FollowDecision) -> None:
        services.remove_decision(obj.pk, mode=request_mode(request), now=vault.clock.now())

    def delete_queryset(self, request: HttpRequest, queryset: QuerySet[FollowDecision]) -> None:
        for decision in queryset:
            services.remove_decision(decision.pk, mode=request_mode(request), now=vault.clock.now())
