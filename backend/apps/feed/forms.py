from datetime import datetime
from typing import Any, ClassVar

from django import forms

from apps.feed import services
from apps.feed.models import ARTICLE_URL_HELP, FEED_URL_HELP, Article, Source
from apps.vault.admin_kit import TaggedEntryForm

SOURCE_FIELDS = ("name", "url", "tags", "favorite")
ARTICLE_FIELDS = ("name", "url", "summary", "published_at", "tags", "favorite")


class SourceForm(TaggedEntryForm):
    url = forms.CharField(
        label="Địa chỉ RSS", help_text=FEED_URL_HELP,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        error_messages={"required": services.InvalidFeedUrl.public_message},
    )  # fmt: skip

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if "name" in self.fields:
            self.fields["name"].label = "Tên"
            self.fields["name"].help_text = "Ví dụ: VnExpress \N{EN DASH} Mới nhất."

    def clean_url(self) -> str:
        value = self.cleaned_data["url"]
        pk = None if self.instance._state.adding else self.instance.pk
        url = services.clean_url(value)
        if url and url == self.initial.get("url"):
            return url
        try:
            return services.check_source_url(value, mode=self.mode, excluding=pk)
        except (services.InvalidFeedUrl, services.SourceExists) as error:
            raise forms.ValidationError(error.public_message) from error

    class Meta:
        model = Source
        fields = SOURCE_FIELDS


class ArticleForm(TaggedEntryForm):
    url = forms.CharField(
        label="Link", help_text=ARTICLE_URL_HELP,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
        error_messages={"required": services.InvalidArticleUrl.public_message},
    )  # fmt: skip
    summary = forms.CharField(
        label="Tóm tắt", required=False, help_text="Để trống được.",
        widget=forms.Textarea(attrs={"rows": 5}),
    )  # fmt: skip

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if "name" in self.fields:
            self.fields["name"].help_text = "Ví dụ: Cách SQLite lưu dữ liệu."

    def clean_url(self) -> str:
        try:
            return services.check_article_url(self.cleaned_data["url"])
        except services.InvalidArticleUrl as error:
            raise forms.ValidationError(error.public_message) from error

    def clean_summary(self) -> str:
        try:
            return services.clean_summary(self.cleaned_data["summary"])
        except services.SummaryTooLong as error:
            raise forms.ValidationError(error.public_message) from error

    def clean_published_at(self) -> datetime | None:
        try:
            return services.clean_published_at(self.cleaned_data["published_at"])
        except services.InvalidPublishedAt as error:
            raise forms.ValidationError(error.public_message) from error

    class Meta:
        model = Article
        fields = ARTICLE_FIELDS
        help_texts: ClassVar[dict[str, str]] = {
            "published_at": "Ví dụ: 29/12/2026, giờ 09:30. Để trống cả hai được."
        }
        error_messages: ClassVar[dict[str, dict[str, str]]] = {
            "published_at": {"invalid_time": "Cần cả giờ, ví dụ 09:30."}
        }

    class Media:
        js = ("vault/date-box.js",)  # Django's own box for a date and a time has only its calendar
