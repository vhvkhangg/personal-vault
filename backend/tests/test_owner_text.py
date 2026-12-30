"""Guard owner-facing text across apps, including future modules."""

import ast
import inspect
import re
import subprocess
import sys
from collections.abc import Iterator
from importlib import import_module
from pathlib import Path
from pkgutil import iter_modules
from types import ModuleType
from typing import Any

import pytest
from django import forms
from django.apps import apps
from django.contrib import admin
from django.core.management import get_commands, load_command_class
from django.core.management.base import BaseCommand
from django.db.models import BaseConstraint
from django.test import RequestFactory
from django.utils import translation

from apps.users.models import User
from apps.vault import entry_boxes
from shared.privacy import REQUEST_MODE_ATTR, PrivacyMode
from tests.helpers import make_owner_client, unlock
from tests.test_outbox_complete import RECORD, SYNC_TABLE

APP_CONFIGS = [config for config in apps.get_app_configs() if config.name.startswith("apps.")]
MODELS = [model for config in APP_CONFIGS for model in config.get_models()]
DIACRITIC = re.compile(
    r"[àáảãạăằắẳẵặâầấẩẫậèéẻẽẹêềếểễệìíỉĩịòóỏõọôồốổỗộơờớởỡợùúủũụưừứửữựỳýỷỹỵđ]", re.I
)


def _modules(package: ModuleType) -> Iterator[ModuleType]:
    yield package
    for module in iter_modules(getattr(package, "__path__", ()), f"{package.__name__}."):
        if module.name.rsplit(".", 1)[-1] not in {"tests", "migrations"}:
            yield from _modules(import_module(module.name))


def _app_classes() -> Iterator[type[Any]]:
    for config in APP_CONFIGS:
        for module in _modules(import_module(config.name)):
            for value in vars(module).values():
                if inspect.isclass(value) and value.__module__ == module.__name__:
                    yield value


def _assert_sentence(message: str) -> None:
    assert DIACRITIC.search(message)
    assert message.endswith(".")


@pytest.mark.parametrize("config", APP_CONFIGS, ids=lambda config: config.label)
def test_project_app_has_an_explicit_vietnamese_name(config: Any) -> None:
    assert config.verbose_name != config.label.title()


@pytest.mark.django_db
@pytest.mark.parametrize("model", MODELS, ids=lambda model: model._meta.label)
def test_models_name_owner_visible_fields_and_constraints(model: Any) -> None:
    with translation.override("vi"):
        assert {"verbose_name", "verbose_name_plural"} <= model._meta.original_attrs.keys()
        model_admin = admin.site._registry.get(model)
        visible = set()
        if model_admin is not None:
            request = RequestFactory().get("/admin/add/")
            request.user = User(is_staff=True, is_superuser=True)
            setattr(request, REQUEST_MODE_ATTR, PrivacyMode.PRIVATE)
            readonly_fields = model_admin.get_readonly_fields(request)
            changelist = f"{model._meta.app_label}_{model._meta.model_name}_changelist"
            list_display = (
                model_admin.list_display
                if any(getattr(url, "name", None) == changelist for url in model_admin.get_urls())
                else ()
            )
            for option in (
                list_display,
                model_admin.list_filter,
                model_admin.fields or (),
                model_admin.readonly_fields,
                model_admin.get_fields(request),
                readonly_fields,
            ):
                for item in option:
                    if isinstance(item, tuple):
                        item = item[0]
                    if isinstance(item, str):
                        visible.add(item)
                    elif inspect.isclass(item) and issubclass(item, admin.SimpleListFilter):
                        assert item.title, item.__name__
            for column in (*list_display, *readonly_fields):
                accessor = getattr(model_admin, column, None) if isinstance(column, str) else column
                if callable(accessor):
                    assert getattr(accessor, "short_description", None), column
        for field in (*model._meta.fields, *model._meta.many_to_many):
            if (field.editable and not field.auto_created) or field.name in visible:
                if (model._meta.label, field.name) in {
                    ("people.Account", "handle"),
                    ("vault.EntryTag", "tag"),
                }:
                    assert field._verbose_name is not None, field.name
                else:
                    assert field.verbose_name != field.name.replace("_", " "), field.name
        for constraint in model._meta.constraints:
            assert (
                constraint.violation_error_message != BaseConstraint.default_violation_error_message
            )
            _assert_sentence(constraint.violation_error_message)


@pytest.mark.parametrize(
    "cls",
    [cls for cls in _app_classes() if isinstance(getattr(cls, "public_message", None), str)],
    ids=lambda cls: f"{cls.__module__}.{cls.__name__}",
)
def test_public_messages_are_vietnamese(cls: Any) -> None:
    from apps.vault.selectors import NSFW_EXACT_MESSAGE, NSFW_SIMILAR_MESSAGE

    # These fixed responses are part of the privacy contract, including punctuation.
    if cls.public_message in (NSFW_EXACT_MESSAGE, NSFW_SIMILAR_MESSAGE):
        assert DIACRITIC.search(cls.public_message)
    else:
        _assert_sentence(cls.public_message)


def test_declared_admin_form_fields_have_labels() -> None:
    for cls in _app_classes():
        if issubclass(cls, forms.BaseForm) and ".admin" in cls.__module__:
            fields: dict[str, forms.Field] = getattr(cls, "declared_fields", {})
            for name, field in fields.items():
                assert field.label, f"{cls.__name__}.{name}"


@pytest.mark.parametrize(
    ("app", "name"),
    [(app, name) for name, app in get_commands().items() if app.startswith("apps.")],
)
def test_management_commands_explain_their_own_options_in_vietnamese(app: str, name: str) -> None:
    command = load_command_class(app, name)
    _assert_sentence(command.help)
    base = BaseCommand().create_parser("manage.py", name)
    for argument in command.create_parser("manage.py", name)._actions[len(base._actions) :]:
        assert isinstance(argument.help, str), argument.dest
        _assert_sentence(argument.help)


@pytest.mark.parametrize(
    ("app", "label"),
    [
        ("vault", "Dữ liệu chung"),
        ("users", "Đăng nhập"),
        ("fiction", "Truyện"),
        ("film", "Phim"),
        ("people", "Người"),
        ("portability", "Xuất dữ liệu"),
        ("sync", "Đồng bộ"),
        ("finance", "Tài chính"),
        ("collection", "Bộ sưu tập"),
        ("media", "Ảnh"),
        ("location", "Địa điểm"),
        ("feed", "Nguồn tin"),
        ("assistant", "Trợ lý"),
    ],
)
def test_app_label_matches_the_spec(app: str, label: str) -> None:
    assert apps.get_app_config(app).verbose_name == label


@pytest.mark.parametrize(
    ("model", "label"),
    [
        ("vault.Entry", "mục"),
        ("collection.Collection", "bộ sưu tập"),
        ("collection.CollectionItem", "mục trong bộ sưu tập"),
        ("media.Media", "ảnh"),
        ("assistant.Chunk", "đoạn"),
        ("vault.EntryName", "tên của mục"),
        ("vault.TagGroup", "nhóm tag"),
        ("vault.Tag", "tag"),
        ("vault.EntryTag", "tag của mục"),
        ("vault.WorkArc", "giai đoạn"),
        ("vault.Country", "quốc gia"),
        ("vault.Language", "ngôn ngữ"),
        ("vault.Currency", "tiền tệ"),
        ("vault.SyncChange", "thay đổi chờ đồng bộ"),
        ("fiction.Fiction", "truyện"),
        ("fiction.Chapter", "chương"),
        ("film.Film", "phim"),
        ("film.Episode", "tập"),
        ("people.Person", "người"),
        ("people.PersonRelationship", "quan hệ với tôi"),
        ("people.Platform", "nền tảng"),
        ("people.Account", "tài khoản"),
        ("people.FollowDecision", "quyết định follow"),
        ("people.Credit", "người tham gia"),
        ("sync.Machine", "máy này"),
        ("sync.ReceivedBundle", "gói đã nhận"),
        ("sync.SyncProblem", "vấn đề đồng bộ"),
        ("sync.Conflict", "xung đột"),
        ("sync.Tombstone", "bản ghi đã xóa"),
        ("sync.AppliedChange", "thay đổi đã áp dụng"),
        ("sync.GiveUp", "lần bỏ gói"),
        ("users.User", "tài khoản đăng nhập"),
        ("finance.Wallet", "ví"),
        ("finance.Category", "danh mục"),
        ("finance.Recurring", "khoản lặp lại"),
        ("finance.RecurringTurn", "lần đến hạn"),
        ("finance.BankMail", "thư ngân hàng"),
        ("knowledge.Note", "ghi chú"),
        ("knowledge.NoteLink", "liên kết của ghi chú"),
        ("feed.Source", "nguồn tin"),
        ("feed.Item", "bài mới"),
        ("feed.Article", "bài đã lưu"),
    ],
)
def test_model_labels_match_the_spec(model: str, label: str) -> None:
    meta = apps.get_model(model)._meta
    assert meta.verbose_name == meta.verbose_name_plural == label


FIELD_TEXT = """\
finance.Category|name|tên|Ví dụ: Cà phê. Tối đa 50 ký tự, không trùng tên với danh mục cùng cấp.
feed.Article|url|link|Ví dụ: https://example.com/bai-viet. App tự bỏ đuôi theo dõi như ?utm_source=…
feed.Article|summary|tóm tắt|
feed.Article|published_at|ngày đăng|
vault.Entry|nsfw|NSFW|Bật: mục này bị ẩn, chỉ thấy sau khi nhập PIN.
vault.Entry|rating|điểm|Từ 1 đến 10; để trống nếu chưa chấm.
vault.Entry|favorite|yêu thích
vault.Entry|updated_at|sửa lần cuối
vault.EntryName|entry|mục
vault.EntryName|text|tên|Ví dụ: Hành trình phương Bắc.
vault.EntryName|language|ngôn ngữ
vault.EntryName|is_primary|tên chính
vault.TagGroup|name|tên
vault.TagGroup|single_choice|chỉ chọn một|Bật: mỗi mục chỉ mang một tag của nhóm, ví dụ \
Kết thúc: HE hoặc BE.
vault.TagGroup|position|thứ tự|Số nhỏ đứng trước, ví dụ: 0.
vault.Tag|group|nhóm
vault.Tag|name|tên
vault.EntryTag|entry|mục
vault.EntryTag|tag|tag
vault.WorkArc|entry|tác phẩm
vault.WorkArc|name|tên giai đoạn|Một sự kiện hoặc một chặng, ví dụ: Đại hội tông môn.
vault.WorkArc|first_group|từ quyển / mùa
vault.WorkArc|first|từ số
vault.WorkArc|last_group|đến quyển / mùa
vault.WorkArc|last|đến số
vault.WorkArc|summary|tóm tắt
vault.Country|code|mã
vault.Country|alpha3|mã 3 chữ
vault.Language|code|mã
vault.Currency|code|mã
vault.Currency|symbol|ký hiệu
vault.Currency|minor_units|số chữ số thập phân
vault.SyncChange|entity|loại bản ghi
vault.SyncChange|entity_id|ID bản ghi
vault.SyncChange|base_rev|phiên bản trước
vault.SyncChange|rev|phiên bản
vault.SyncChange|operation|thay đổi
vault.SyncChange|created_at|lúc tạo
vault.SyncChange|sent_at|lúc gửi
vault.SyncChange|bundle|gói số
vault.SyncChange|took|thứ bị xóa theo
fiction.Fiction|format|định dạng
fiction.Fiction|chapter_count|số chương|Ví dụ: 120. Để trống nếu chưa biết.
fiction.Fiction|volume_chapters|số chương từng quyển|Chỉ điền khi mỗi quyển đếm lại từ chương 1. \
Ví dụ: 12, 10, 15 (quyển 1 có 12 chương). Chưa rõ quyển nào thì ghi 0.
fiction.Fiction|progress_volume|quyển đang đọc
fiction.Fiction|progress_kind|loại tiến độ
fiction.Fiction|progress_number|số đang đọc
fiction.Chapter|story|truyện
fiction.Chapter|volume|quyển|Để trống nếu truyện đếm chương một mạch.
fiction.Chapter|kind|loại
fiction.Chapter|number|số|Ví dụ: 12 hoặc 15.5.
fiction.Chapter|title|tên chương
fiction.Chapter|marked|có đoạn hay|Tick khi chương này có đoạn đáng nhớ. \
Viết ghi chú thì app tự tick.
fiction.Chapter|note|ghi chú|Vì sao đáng nhớ. Hiện ngay dưới Nhận xét của truyện.
fiction.Chapter|summary|tóm tắt
film.Film|format|định dạng
film.Film|style|hình thức
film.Film|adapted_from|chuyển thể từ
film.Episode|film|phim
film.Episode|season|mùa
film.Episode|number|số tập
film.Episode|title|tên tập|Ví dụ: Tập đặc biệt; tối đa 200 ký tự.
film.Episode|marked|có đoạn hay|Tick khi tập này có đoạn đáng nhớ. \
Viết ghi chú thì app tự tick.
film.Episode|note|ghi chú|Vì sao đáng nhớ. Hiện ngay dưới Nhận xét của phim.
film.Episode|summary|tóm tắt
people.Person|role|loại người
people.Person|relationship_note|mô tả quan hệ|Ví dụ: anh họ, bạn đại học; tối đa 200 ký tự.
people.Person|lost_contact|không còn liên lạc|Tick nếu hai người không còn liên lạc.
people.Person|country|quốc gia
people.Person|gender|giới tính
people.Person|birth_year|năm sinh|Ví dụ: 1995.
people.Person|birth_month|tháng sinh
people.Person|birth_day|ngày sinh|Sinh nhật cần cả ngày và tháng.
people.Person|note|ghi chú
people.PersonRelationship|person|người
people.PersonRelationship|kind|quan hệ
people.Platform|name|tên
people.Platform|seeded|có sẵn
people.Account|platform|nền tảng
people.Account|handle|handle|Ví dụ: @tenkenh.
people.Account|external_id|ID|Mã số của tài khoản trên nền tảng, nếu biết.
people.Account|url|link|Ví dụ: https://www.tiktok.com/@tenkenh.
people.Account|holder|người sở hữu
people.Account|note|ghi chú
people.FollowDecision|account|tài khoản
people.FollowDecision|status|quyết định
people.FollowDecision|decided_on|ngày|Không sau hôm nay.
people.FollowDecision|reason|lý do
people.FollowDecision|seen_at|nơi thấy|Ví dụ: video gợi ý trên TikTok.
people.Credit|work|tác phẩm
people.Credit|person|người
people.Credit|role|vai trò
people.Credit|character|nhân vật
people.Credit|position|thứ tự
sync.Machine|name|tên máy
sync.Machine|fresh_from|số gói sau khôi phục
sync.ReceivedBundle|machine|máy gửi
sync.ReceivedBundle|sequence|gói số
sync.ReceivedBundle|received_at|lúc nhận
sync.ReceivedBundle|applied_at|lúc áp dụng
sync.ReceivedBundle|given_up_at|lúc bỏ hẳn
sync.SyncProblem|machine|máy
sync.SyncProblem|kind|vấn đề
sync.SyncProblem|sequence|gói số
sync.SyncProblem|seen_at|lúc thấy
sync.Conflict|entity|loại bản ghi
sync.Conflict|entity_id|ID bản ghi
sync.Conflict|kind|loại xung đột
sync.Conflict|machine|máy kia
sync.Conflict|sequence|gói số
sync.Conflict|local_rev|phiên bản máy này
sync.Conflict|incoming|bản máy kia
sync.Conflict|detected_at|lúc phát hiện
sync.Conflict|closed_at|lúc đóng
sync.Conflict|closed_how|cách giải quyết
sync.Tombstone|entity|loại bản ghi
sync.Tombstone|entity_id|ID bản ghi
sync.Tombstone|rev|phiên bản
sync.Tombstone|deleted_at|lúc xóa
sync.Tombstone|took|thứ bị xóa theo
sync.AppliedChange|machine|máy gửi
sync.AppliedChange|sequence|gói số
sync.AppliedChange|entity|loại bản ghi
sync.AppliedChange|entity_id|ID bản ghi
sync.AppliedChange|revs|phiên bản
sync.GiveUp|machine|máy
sync.GiveUp|from_sequence|từ gói
sync.GiveUp|before_sequence|đến trước gói
sync.GiveUp|asked_at|lúc hỏi
sync.GiveUp|asked_in|hỏi trong gói
sync.GiveUp|declared_in|báo trong gói
sync.GiveUp|resent_in|gửi lại trong gói
fiction.Fiction film.Film|country|quốc gia
fiction.Fiction film.Film|original_language|ngôn ngữ gốc
fiction.Fiction film.Film|year|năm|Năm ra mắt, ví dụ: 2019.
fiction.Fiction film.Film|release_status|trạng thái phát hành
fiction.Fiction film.Film|status|trạng thái
fiction.Fiction film.Film|review|nhận xét
fiction.Fiction film.Film|summary|tóm tắt|Cả câu chuyện, kể cả kết.
fiction.Fiction film.Film|ideas|ý tưởng để học|\
Ví dụ: cách dựng thế giới, nhân vật, xung đột, bất ngờ.
vault.Country|name_vi|tên tiếng Việt|Ví dụ: Việt Nam.
vault.Country|name_en|tên tiếng Anh|Ví dụ: Vietnam.
vault.Language|name_vi|tên tiếng Việt|Ví dụ: Tiếng Việt.
vault.Language|name_en|tên tiếng Anh|Ví dụ: Vietnamese.
vault.Currency|name_vi|tên tiếng Việt|Ví dụ: Đồng Việt Nam.
vault.Currency|name_en|tên tiếng Anh|Ví dụ: Vietnamese dong.
vault.Country vault.Language vault.Currency|common|thường dùng|Bật: đứng đầu danh sách chọn.
location.Place|last_visited_on|ghé gần nhất|Ví dụ: 20/12/2026, 12/2026 hoặc 2026. \
Lần sau ghé lại thì sửa ngày ở đây. Điền ngày thì trạng thái tự thành Đã đến.
location.Place|price_low|giá thấp nhất
location.Place|price_high|giá cao nhất
location.Place|currency|tiền tệ
media.Media|deleted_at|lúc bỏ vào thùng rác
media.Media|caption|chú thích|Ví dụ: Bàn cạnh cửa sổ. Tối đa 300 ký tự.
"""


@pytest.mark.parametrize(
    ("models", "field", "label", "help_text"),
    [tuple((row + "|").split("|")[:4]) for row in FIELD_TEXT.splitlines()],
)
def test_model_field_text_matches_the_spec(
    models: str, field: str, label: str, help_text: str
) -> None:
    for model in models.split():
        meta_field = apps.get_model(model)._meta.get_field(field)
        assert meta_field.verbose_name == label
        if help_text:
            assert meta_field.help_text == help_text


@pytest.mark.parametrize(
    ("model", "name", "expected"),
    [
        ("vault.SyncChange", "operation", [("upsert", "tạo / sửa"), ("tombstone", "xóa hẳn")]),
        (
            "fiction.Chapter",
            "kind",
            [("chapter", "Chương"), ("extra", "Ngoại truyện")],
        ),
    ],
)
def test_choice_values_and_labels_match_the_spec(
    model: str, name: str, expected: list[tuple[str, str]]
) -> None:
    assert list(apps.get_model(model)._meta.get_field(name).choices) == expected


def test_record_labels_cover_every_synced_record() -> None:
    from apps.vault import selectors

    label = selectors.record_label
    assert label("vault.entry") == "Bản ghi chính"
    assert label("finance.category") == "Danh mục"
    assert label("some.unknown") == "Bản ghi khác"
    for entity, kind in SYNC_TABLE.items():
        if kind == RECORD:
            assert label(entity) not in (entity, "Bản ghi khác")


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("admin_name", "example"),
    [
        ("fiction_fiction", "Hành trình phương Bắc"),
        ("film_film", "Mùa hè năm ấy"),
        ("people_person", "Nguyễn Văn A"),
        ("people_account", "Kênh nấu ăn của Mai"),
        ("finance_wallet", "Tiền mặt"),
    ],
)
def test_admin_add_form_uses_a_name_example_for_its_record(admin_name: str, example: str) -> None:
    from django.urls import reverse

    client = make_owner_client()
    unlock(client)
    page = client.get(reverse(f"admin:{admin_name}_add"))
    assert page.status_code == 200
    assert f"Ví dụ: {example}. Tên khác thêm sau." in page.content.decode()


@pytest.mark.django_db
def test_admin_account_add_form_uses_model_labels_for_its_pickers() -> None:
    client = make_owner_client()
    unlock(client)
    response = client.get("/admin/people/account/add/")
    assert response.status_code == 200
    fields = response.context["adminform"].form.fields
    assert fields["holder"].label == "Người sở hữu"
    assert fields["platform"].label == "Nền tảng"


@pytest.mark.django_db
def test_account_form_and_constraint_explain_identity_the_same_way() -> None:
    from apps.people.models import ACCOUNT_IDENTITY_MESSAGE, Account
    from apps.people.tests.factories import tiktok

    client = make_owner_client()
    unlock(client)
    page = client.post("/admin/people/account/add/", {"name": "Kênh thử", "platform": tiktok().pk})
    assert page.status_code == 200
    constraint = next(
        c for c in Account._meta.constraints if c.name == "people_account_has_identity"
    )
    assert constraint.violation_error_message == ACCOUNT_IDENTITY_MESSAGE
    assert set(page.context["adminform"].form.non_field_errors()) == {
        constraint.violation_error_message
    }


@pytest.mark.django_db
def test_assistant_admin_shows_search_scope_and_rebuild_help() -> None:
    client = make_owner_client()
    unlock(client)
    for url in ("/admin/reader/page/read/", "/admin/assistant/chunk/search/"):
        html = client.get(url).content.decode()
        assert ">Tìm trong</label>" in html
        labels = [
            html.index(f">{label}</option>")
            for label in ("Tất cả", "Trang vault", "Truyện", "Phim", "Địa điểm")
        ]
        assert labels == sorted(labels)
    assert ">Cập nhật chỉ mục</button>" in html
    assert (
        "Dùng khi truyện, phim hoặc địa điểm chưa tìm thấy được, "
        "ví dụ sau khi khôi phục bản sao lưu cũ." in html
    )


def test_assistant_lookup_has_the_specified_reason_and_direction_texts() -> None:
    from apps.assistant.lookups import DIRECTION_TEXTS, REASON_TEXTS

    assert REASON_TEXTS == {"link": "Có liên kết tới trang này", "name": "Nhắc tên “{name}”"}
    assert DIRECTION_TEXTS == {
        "out": "trang này liên kết tới",
        "in": "liên kết về trang này",
        "both": "hai chiều",
    }


MODE_NAMES = re.compile(r"riêng tư|công khai", re.IGNORECASE)
# Not on screen: `render.py` reads the summary line older exports carry.
MODE_NAME_EXEMPT = {("portability/render.py", "chỉ mục công khai|gồm cả mục riêng tư")}


def _python_texts(root: Path) -> Iterator[tuple[str, str]]:
    """Every string in the code under `root`, so labels, help texts and messages too."""
    for path in sorted(root.rglob("*.py")):
        where = path.relative_to(root).as_posix()
        if {"tests", "migrations"}.isdisjoint(path.relative_to(root).parts):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    yield where, node.value


def test_no_text_names_a_display_mode_private_or_public() -> None:
    """The owner sees "NSFW" and "Nhập PIN", never a level or a mode."""
    assert MODE_NAMES.search("Mở khóa Riêng tư")
    assert MODE_NAMES.search("Chỉ mục công khai")
    backend = Path(__file__).resolve().parents[1]
    texts = [
        *_owner_texts(),
        *_python_texts(backend / "apps"),
        *_python_texts(backend / "config"),
        *_python_texts(backend / "shared"),
    ]
    assert ("vault/services/core.py", "Nhập PIN để thêm, đánh dấu hoặc bỏ dấu NSFW.") in texts
    offenders = [
        (where, text)
        for where, text in texts
        if MODE_NAMES.search(text) and (where, text) not in MODE_NAME_EXEMPT
    ]
    assert offenders == []


FORBIDDEN_OWNER_TERMS = re.compile(r"passphrase|sync_setup|PV_SYNC_DIR", re.IGNORECASE)


def _owner_texts() -> Iterator[tuple[str, str]]:
    from apps.sync.selectors import PROBLEM_MESSAGES

    for config in APP_CONFIGS:
        yield f"app:{config.label}", str(config.verbose_name)
    for model in MODELS:
        meta = model._meta
        yield f"{meta.label}:verbose_name", str(meta.verbose_name)
        yield f"{meta.label}:verbose_name_plural", str(meta.verbose_name_plural)
        for field in (*meta.fields, *meta.many_to_many):
            if field.verbose_name:
                yield f"{meta.label}.{field.name}:verbose_name", str(field.verbose_name)
            if getattr(field, "help_text", ""):
                yield f"{meta.label}.{field.name}:help_text", str(field.help_text)
            for value, label in getattr(field, "flatchoices", ()):
                yield f"{meta.label}.{field.name}:choice:{value}", str(label)
        for constraint in meta.constraints:
            yield (
                f"{meta.label}:constraint:{constraint.name}",
                str(constraint.violation_error_message),
            )
    for cls in _app_classes():
        message = getattr(cls, "public_message", None)
        if isinstance(message, str):
            yield f"{cls.__module__}.{cls.__name__}.public_message", message
    for name, app in get_commands().items():
        if not app.startswith("apps."):
            continue
        command = load_command_class(app, name)
        yield f"command:{name}:help", str(command.help)
        base = BaseCommand().create_parser("manage.py", name)
        for argument in command.create_parser("manage.py", name)._actions[len(base._actions) :]:
            if isinstance(argument.help, str):
                yield f"command:{name}:{argument.dest}", argument.help
    for kind, message in PROBLEM_MESSAGES.items():
        yield f"sync.PROBLEM_MESSAGES:{kind}", message
    apps_dir = Path(__file__).resolve().parents[1] / "apps"
    for template in sorted(apps_dir.glob("*/templates/**/*.html")):
        yield template.relative_to(apps_dir).as_posix(), template.read_text(encoding="utf-8")


def test_sync_fix_1_messages_match_the_spec() -> None:
    from apps.sync import services

    assert services.StaleFolderCopy.public_message == (
        "Bản chép này cũ hơn thư mục đang dùng: thiếu lần đồng bộ mới nhất của máy này. "
        "Chép lại cả thư mục sang chỗ mới rồi chọn lại."
    )
    assert services.NewerOwnBundle.public_message == (
        "Có gói đồng bộ do phiên bản app mới hơn tạo; hãy cập nhật app trước."
    )
    assert services.KeyStoreUnreadable.public_message == (
        "Windows chưa cho đọc chìa khóa đã lưu trên máy này. Khởi động lại máy rồi thử lại."
    )


def test_fix_2_owner_texts_match_the_spec() -> None:
    from apps.finance import admin as finance_admin
    from apps.finance import services as finance_services

    assert (
        finance_services.WalletDateAfterToday.public_message
        == "Ngày bắt đầu không được sau hôm nay."
    )
    assert finance_admin.LedgerCurrencyFilter.title == "tiền tệ"


def test_bank_mail_owner_texts_match_the_spec() -> None:
    from datetime import UTC, date, datetime

    from apps.finance import displays
    from apps.finance import services as finance_services
    from apps.finance.mails import WaitingMailRow
    from apps.finance.models import BankMail, BankMailKind, LedgerSource, WaitingReason, Wallet
    from apps.vault import selectors as vault_selectors

    assert vault_selectors.record_label("finance.bankmail") == "Thư ngân hàng"
    assert LedgerSource.MAIL.label == "Thư ngân hàng"
    tails_field = Wallet._meta.get_field("mail_tails")
    assert tails_field.verbose_name == "số cuối trong thư"
    assert tails_field.help_text == (
        "Ví dụ: 6789, 4321. Ví MoMo ghi momo. "
        "App tự điền khi bạn chọn ví ở trang Cần xem lại. "
        "Hai thẻ trùng số cuối: ghi ở cả hai ví, app sẽ hỏi từng lần."
    )
    assert finance_services.InvalidMailTails.public_message == (
        "Ghi 4 số cuối, cách nhau bằng dấu phẩy, ví dụ: 6789, 4321; ví MoMo ghi momo."
    )
    assert (
        finance_services.MailOtherCurrency(
            wallet_currency="USD", mail_currency="VND"
        ).public_message
        == "Ví này dùng USD, còn thư ghi VND: bấm “Sửa rồi ghi” để nhập số tiền ví đã trừ."
    )
    assert finance_services.MailChangedMeanwhile.public_message == (
        finance_services.TurnChangedMeanwhile.public_message
    )
    assert finance_services.BankMailReopenOnly.public_message == (
        "Muốn ghi lại khoản này thì bấm “Đưa lại” ở trang “Thư ngân hàng”."
    )

    sample_mail = BankMail(
        kind=BankMailKind.MB_CARD,
        message_id="msg1",
        mailbox="a" * 64,
        sent_at=datetime(2026, 12, 25, 1, 0, tzinfo=UTC),
        tail="4321",
        paid_from="MB Bank",
    )

    def _row(reason: WaitingReason | None, *, amount: int | None = None) -> WaitingMailRow:
        return WaitingMailRow(
            mail=sample_mail,
            day=date(2026, 12, 25),
            payee_display="",
            note="",
            wallet=None,
            wallets=(),
            target=None,
            amount=amount,
            is_foreign=reason is WaitingReason.FOREIGN_AMOUNT,
            remember=False,
            reason=reason,
            announced_before=date(2026, 12, 25),
            state="",
        )

    assert displays.waiting_reason_text(_row(None)) == ""
    assert (
        displays.waiting_reason_text(_row(WaitingReason.CHECK_FAILED))
        == "Không chắc thư này do ngân hàng gửi. Mở thư kiểm tra trước khi ghi."
    )
    assert (
        displays.waiting_reason_text(_row(WaitingReason.NOT_READ))
        == "App không đọc được thư này. Bấm “Mở thư”, rồi “Sửa rồi ghi” để tự điền, hoặc “Bỏ qua”."
    )
    assert (
        displays.waiting_reason_text(_row(WaitingReason.ANNOUNCED_BEFORE))
        == "Có thể khoản này đã được báo ở thư ngày 25/12/2026. Trùng thì bấm “Bỏ qua”."
    )
    assert displays.waiting_reason_text(_row(WaitingReason.MOMO_OTHER_SOURCE)) == (
        "Trả bằng “MB Bank”, không phải Ví MoMo: chọn ví. "
        "MB cũng báo khoản này thì chỉ ghi một thư."
    )
    assert (
        displays.waiting_reason_text(_row(WaitingReason.UNKNOWN_TAIL))
        == "Chọn ví cho số cuối 4321 ở trên trước."
    )
    assert (
        displays.waiting_reason_text(_row(WaitingReason.SHARED_TAIL))
        == "Hai ví cùng số cuối này: chọn ví."
    )
    assert (
        displays.waiting_reason_text(_row(WaitingReason.CLOSED_WALLET))
        == finance_services.WalletClosed.public_message
    )
    assert displays.waiting_reason_text(_row(WaitingReason.BEFORE_WALLET_START)) == (
        "Trước ngày bắt đầu của ví: số dư đầu có thể đã tính khoản này. Đúng vậy thì bấm “Bỏ qua”."
    )
    assert (
        displays.waiting_reason_text(_row(WaitingReason.FOREIGN_AMOUNT, amount=315_000))
        == "Ước tính từ lần trước: sửa theo số ngân hàng đã trừ."
    )
    assert (
        displays.waiting_reason_text(_row(WaitingReason.FOREIGN_AMOUNT, amount=None))
        == "Nhập số tiền ngân hàng đã trừ."
    )


def test_owner_text_never_mentions_passphrase_sync_setup_or_pv_sync_dir() -> None:
    assert FORBIDDEN_OWNER_TERMS.search("Nhập lại passphrase")
    assert FORBIDDEN_OWNER_TERMS.search("chạy sync_setup")
    assert FORBIDDEN_OWNER_TERMS.search("thêm PV_SYNC_DIR vào file .env")
    offenders = [
        f"{where}: {text}" for where, text in _owner_texts() if FORBIDDEN_OWNER_TERMS.search(text)
    ]
    assert offenders == []


def test_the_boxes_on_every_entry_page_have_a_vietnamese_title() -> None:
    titles = [box.title for box in entry_boxes.boxes()]
    assert "Nằm trong bộ sưu tập" in titles
    assert all(DIACRITIC.search(title) and title[0].isupper() for title in titles)


@pytest.mark.django_db
def test_every_admin_form_label_starts_with_a_capital() -> None:
    """Labels declared on admin forms match Django's capfirst() model field labels."""
    import importlib
    import pkgutil

    from django import forms
    from django.contrib import admin
    from django.test import RequestFactory

    import apps as project_apps
    from apps.users.models import User
    from shared.privacy import REQUEST_MODE_ATTR, PrivacyMode

    request = RequestFactory().get("/admin/")
    request.user = User(is_staff=True, is_superuser=True)
    setattr(request, REQUEST_MODE_ATTR, PrivacyMode.PRIVATE)

    offenders: list[str] = []

    def check_fields(where: str, fields: dict[str, forms.Field]) -> None:
        for name, field in fields.items():
            if field.widget.is_hidden:
                continue
            label = str(field.label) if field.label is not None else ""
            if label and label[0].islower():
                offenders.append(f"{where}.{name}: {label!r}")

    for model, model_admin in sorted(
        admin.site._registry.items(), key=lambda pair: pair[0]._meta.label_lower
    ):
        if not model.__module__.startswith("apps."):
            continue
        if not (
            model_admin.has_add_permission(request) or model_admin.has_change_permission(request)
        ):
            continue
        add_form = model_admin.get_form(request, obj=None, change=False)()
        check_fields(f"{model._meta.label}[add]", add_form.fields)
        for inline in model_admin.get_inline_instances(request):
            inline_form = inline.get_formset(request).form()
            check_fields(f"{model._meta.label}/{inline.model._meta.label}", inline_form.fields)

    # Also check dynamic change forms built only for existing records (e.g. story progress select).
    from datetime import UTC, datetime

    from apps.fiction import services as fiction_services
    from apps.fiction.models import Fiction, FictionFormat
    from apps.vault.models import NameLanguage
    from apps.vault.services import NewName

    story = fiction_services.create_fiction(
        mode=PrivacyMode.PRIVATE,
        now=datetime(2026, 6, 1, 9, 0, tzinfo=UTC),
        names=[NewName("Truyện kiểm tra nhãn", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=10,
    )
    story_admin = admin.site._registry[Fiction]
    story_change_form = story_admin.get_form(request, obj=story, change=True)(instance=story)
    assert isinstance(story_change_form.fields["progress"], forms.ChoiceField)
    check_fields("fiction.Fiction[change]", story_change_form.fields)

    seen_forms: set[type[forms.BaseForm]] = set()
    for mod in pkgutil.walk_packages(project_apps.__path__, project_apps.__name__ + "."):
        if ".tests" in mod.name or ".migrations" in mod.name:
            continue
        module = importlib.import_module(mod.name)
        for attr in vars(module).values():
            if (
                isinstance(attr, type)
                and issubclass(attr, forms.BaseForm)
                and attr is not forms.BaseForm
                and attr.__module__.startswith("apps.")
                and attr not in seen_forms
            ):
                seen_forms.add(attr)
                check_fields(
                    f"{attr.__module__}.{attr.__name__}",
                    getattr(attr, "base_fields", {}),
                )

    assert offenders == []


def test_trash_page_owner_texts_match_the_spec() -> None:
    from apps.media.admin_trash import MEDIA_TRASH_KEY
    from apps.vault import admin_trash, trash_kinds

    assert admin_trash.PAGE_TITLE == "Thùng rác"
    assert admin_trash.EMPTY_MESSAGE == "Thùng rác trống."
    assert admin_trash.PURGED_MESSAGE == "Đã xóa hẳn."
    assert admin_trash.EMPTIED_MESSAGE == "Đã dọn thùng rác."
    assert admin_trash.ITEM_STALE_MESSAGE == "Mục này vừa thay đổi. Xem lại Thùng rác rồi bấm lại."
    assert admin_trash.TRASH_STALE_MESSAGE == "Thùng rác vừa thay đổi. Xem lại rồi bấm lại."
    assert admin_trash.restored_message("Truyện A") == "Đã khôi phục “Truyện A”."
    assert admin_trash.confirm_delete_message("Truyện A", "Truyện") == (
        "Xóa hẳn “Truyện A” (Truyện)? Mọi thứ thuộc về nó cũng mất, "
        "ảnh thì mất cả trên Google Drive và hai máy, không lấy lại được."
    )
    assert admin_trash.confirm_delete_message("Ảnh của A", "Ảnh", source=MEDIA_TRASH_KEY) == (
        "Xóa hẳn ảnh này? Ảnh mất cả trên Google Drive và hai máy, không lấy lại được."
    )
    assert admin_trash.confirm_empty_message(12) == (
        "Xóa hẳn cả 12 mục đang hiện trong Thùng rác (mọi trang)? "
        "Ảnh mất cả trên Google Drive và hai máy, không lấy lại được."
    )
    assert admin_trash.emptied_partial_message(1) == "Đã dọn thùng rác, trừ 1 mục chưa xóa được."

    # Without `media` registered, vault's trash page uses its own texts without Google Drive.
    saved = dict(trash_kinds._REGISTRY)
    trash_kinds._REGISTRY.pop(MEDIA_TRASH_KEY, None)
    try:
        assert admin_trash.confirm_delete_message("Truyện A", "Truyện") == (
            "Xóa hẳn “Truyện A” (Truyện)? Mọi thứ thuộc về nó cũng mất, không lấy lại được."
        )
        assert admin_trash.confirm_empty_message(12) == (
            "Xóa hẳn cả 12 mục đang hiện trong Thùng rác (mọi trang)? Không lấy lại được."
        )
    finally:
        trash_kinds._REGISTRY.clear()
        trash_kinds._REGISTRY.update(saved)


def test_media_trash_owner_texts_match_the_spec() -> None:
    from apps.media import admin as media_admin
    from apps.media import errors as media_errors
    from apps.media.models import TRASHED_PRIMARY_MESSAGE

    assert media_admin.TRASH_ONE_QUESTION == "Bỏ ảnh này vào Thùng rác?"
    assert media_admin.TRASH_MANY_QUESTION == "Bỏ những ảnh này vào Thùng rác?"
    assert media_admin.TRASHED_MESSAGE == "Đã bỏ ảnh vào Thùng rác."
    assert (
        media_errors.PictureInTrash.public_message
        == "Ảnh này đang ở trong Thùng rác. Khôi phục nó thay vì thêm lại."
    )
    assert TRASHED_PRIMARY_MESSAGE == "Ảnh trong Thùng rác không thể là ảnh chính."


def test_picture_check_owner_texts_match_the_spec() -> None:
    from apps.media import errors as media_errors
    from apps.media.admin_check import LOST_IN_TRASH, STATE_TEXTS
    from apps.media.services import CheckState
    from apps.media.services.check_run import FINE_MESSAGE, STOPPED_MESSAGE

    to_drive, to_here = "“Sửa” chép lại lên Google Drive", "“Sửa” tải lại về máy này"
    assert {state: (text.state, text.todo) for state, text in STATE_TEXTS.items()} == {
        CheckState.MISSING_ON_DRIVE: ("Thiếu trên Google Drive, máy này còn giữ", to_drive),
        CheckState.DAMAGED_ON_DRIVE: ("Hỏng trên Google Drive, máy này còn giữ", to_drive),
        CheckState.MISSING_HERE: ("Chưa có trên máy này, Google Drive còn", to_here),
        CheckState.DAMAGED_HERE: ("Hỏng trên máy này, Google Drive còn", to_here),
        CheckState.NO_GOOD_COPY: (
            "Không có bản nào tốt ở máy này và Google Drive",
            "Mở app ở máy kia, bấm Kiểm tra ảnh ở đó. Không còn ở đâu nữa thì xóa ảnh này, "
            "xóa hẳn nó trong Thùng rác, rồi thêm lại.",
        ),
        CheckState.STILL_COMING: (
            "Ảnh mới, có thể Google Drive chưa tải xong.",
            "Chờ một lát rồi mở lại trang này.",
        ),
    }
    assert LOST_IN_TRASH == (
        "Mở app ở máy kia, bấm Kiểm tra ảnh ở đó. "
        "Không còn ở đâu nữa thì xóa hẳn ảnh này trong Thùng rác rồi thêm lại."
    )
    assert FINE_MESSAGE == "Các ảnh này đã ổn, không cần sửa gì."
    assert STOPPED_MESSAGE == "Việc kiểm tra dừng giữa chừng. Bấm lại để làm tiếp."
    assert media_errors.CheckRunning.public_message == "Đang kiểm tra rồi. Chờ xong rồi bấm lại."


def test_the_sentences_of_the_admin_leave_the_id_out() -> None:
    """Django's own texts, where it writes `str(obj)` (docs/plans/gaps-14-admin-names.md)."""
    named = {"name": "truyện", "obj": "ID", "object": "ID", "fields": "Tên"}
    counted = {"name": "truyện", "obj": "ID", "key": "ID", "count": 3, "items": "truyện"}
    braces = {
        "The {name} “{obj}” was added successfully.": "Đã thêm truyện.",
        "The {name} “{obj}” was added successfully. You may add another {name} below.": (
            "Đã thêm truyện. Bạn có thể thêm truyện khác bên dưới."
        ),
        "You may edit it again below.": "Bạn có thể sửa tiếp bên dưới.",
        "The {name} “{obj}” was changed successfully.": "Đã lưu truyện.",
        "The {name} “{obj}” was changed successfully. You may edit it again below.": (
            "Đã lưu truyện. Bạn có thể sửa tiếp bên dưới."
        ),
        "The {name} “{obj}” was changed successfully. You may add another {name} below.": (
            "Đã lưu truyện. Bạn có thể thêm truyện khác bên dưới."
        ),
        "Added {name} “{object}”.": "Đã thêm truyện.",
        "Changed {fields} for {name} “{object}”.": "Đã thay đổi Tên cho truyện.",
        "Deleted {name} “{object}”.": "Đã xóa truyện.",
    }
    percents = {
        "The %(name)s “%(obj)s” was deleted successfully.": "Đã xóa truyện.",
        "Successfully deleted %(count)d %(items)s.": "Đã xóa 3 truyện.",
        "%(name)s with ID “%(key)s” doesn\u2019t exist. Perhaps it was deleted?": (
            "Không tìm thấy truyện này. Có thể mục đó đã bị xóa."
        ),
    }
    with translation.override("vi"):
        said = {text: translation.gettext(text).format(**named) for text in braces}
        said |= {text: translation.gettext(text) % counted for text in percents}
        assert said == braces | percents
        assert translation.gettext("Select this object for an action - {}") == "Chọn mục này"
        assert translation.gettext("Change history: %s") % "ID" == "Lịch sử thay đổi"


def test_the_compiled_texts_match_their_source() -> None:
    script = Path(__file__).resolve().parents[2] / "scripts/compile_messages.py"
    checked = subprocess.run([sys.executable, str(script), "--check"], capture_output=True)
    assert checked.returncode == 0, checked.stderr


def test_nearby_owner_texts_match_the_spec() -> None:
    from apps.location import services
    from apps.location.models import COORDINATES_HELP

    assert COORDINATES_HELP.endswith(" Dán cả link dài của Google Maps cũng được.")
    assert services.LinkWithoutPoint.public_message == (
        "Link này không chứa tọa độ. Mở nó trên máy tính, nhấp chuột phải vào đúng điểm rồi "
        "chép dòng số đầu tiên."
    )


def test_note_link_owner_texts_match_the_spec() -> None:
    from apps.knowledge.admin import KEPT_TITLE_MESSAGE
    from apps.knowledge.page import NOTE_TEXTS

    assert KEPT_TITLE_MESSAGE == "Giữ tên cũ làm tên khác vì có {n} ghi chú đang liên kết tới."
    assert (NOTE_TEXTS.missing_page, NOTE_TEXTS.missing_heading) == (
        "Chưa có ghi chú này",
        "Ghi chú có, mục nhỏ này không có",
    )
    assert NOTE_TEXTS.other_file == "Không phải ghi chú, app không mở được."
    assert NOTE_TEXTS.remote_image == "Ảnh ngoài app, không tải."
    assert NOTE_TEXTS.file_embed == "Tệp {name}: app không mở được."
    assert NOTE_TEXTS.embed_mark == " (nhúng)"


def test_note_picture_owner_texts_match_the_spec() -> None:
    from apps.knowledge.admin import ADD_PAGE_PICTURES
    from apps.knowledge.page import NOTE_TEXTS
    from apps.media.admin import IN_TEXT_MESSAGE

    assert NOTE_TEXTS.missing_picture == "Ảnh này không còn."
    assert ADD_PAGE_PICTURES == "Lưu ghi chú trước, rồi thêm ảnh ở đây."
    assert IN_TEXT_MESSAGE == "Ảnh này đang nằm trong nội dung ghi chú."


def test_api_date_owner_texts_match_the_spec() -> None:
    from shared import api_date

    assert api_date.DATE_MESSAGE == "Ngày ghi như 2026-12-29."
    assert api_date.DATETIME_MESSAGE == "Ngày ghi như 2026-12-29 hoặc 2026-12-29T08:30."
