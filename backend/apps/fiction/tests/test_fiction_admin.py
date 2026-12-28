"""Story admin writes through the services."""

from datetime import UTC, datetime
from decimal import Decimal

import pytest
from django.test import Client

from apps.fiction.models import STATUS_LABELS, Fiction, FictionFormat
from apps.fiction.tests.factories import T0, make_fiction
from apps.vault import services as vault
from apps.vault.models import (
    OPEN_RUN_HAS_END_MESSAGE,
    RUN_DATE_HELP,
    SECOND_OPEN_RUN_MESSAGE,
    ProgressStatus,
    RunStatus,
    WorkRun,
)
from apps.vault.selectors import visible
from apps.vault.services import InvalidRun, InvalidRunDate, RunData, RunDatesReversed, WorkData
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind
from tests.helpers import FakeClock, change_token, make_owner_client, unlock


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_admin_adds_a_story_with_its_name_and_progress(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/fiction/fiction/add/",
        {"name": "Truyện từ admin", "format": FictionFormat.TEXT, "progress": "  Chương 12 ",
         "review": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 302
    story = Fiction.objects.get()
    assert story.kind == Fiction.entry_kind()
    assert story.names.get().text == "Truyện từ admin"
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("12"))


@pytest.mark.django_db
def test_admin_form_keeps_story_fields_and_progress_after_status(admin_client: Client) -> None:
    add_page = admin_client.get("/admin/fiction/fiction/add/")
    add_fields = [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in next(iter(add_page.context["adminform"]))
        for field in line
    ]
    assert add_fields == [
        "name",
        "format",
        "chapter_count",
        "volume_chapters",
        "status",
        "progress",
        "release_status",
        "year",
        "country",
        "original_language",
        "review",
        "summary",
        "ideas",
        "nsfw",
    ]
    story = make_fiction("Truyện thứ tự")
    change_page = admin_client.get(f"/admin/fiction/fiction/{story.pk}/change/")
    change_fields = [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in next(iter(change_page.context["adminform"]))
        for field in line
    ]
    assert change_fields == [
        "format",
        "chapter_count",
        "volume_chapters",
        "status",
        "progress",
        "release_status",
        "year",
        "country",
        "original_language",
        "review",
        "marked_chapters",
        "summary",
        "ideas",
        "arcs",
        "ai_summaries",
        "chapters",
        "runs",
        "credits",
        "adaptations",
        "pv_state",
        "nsfw",
    ]


@pytest.mark.django_db
def test_admin_edits_through_the_service(admin_client: Client) -> None:
    story = make_fiction()
    rev = story.rev
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    response = admin_client.post(
        url,
        {**change_token(admin_client, url), "format": FictionFormat.COMIC, "progress": "Chương 9",
         "review": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 302
    story.refresh_from_db()
    assert (story.format, story.progress_place) == (
        FictionFormat.COMIC,
        Place(0, PlaceKind.CHAPTER, Decimal("9")),
    )
    assert story.rev != rev  # stamped: went through save_with_stamp


@pytest.mark.django_db
def test_admin_shows_a_bad_year_as_a_form_error(admin_client: Client) -> None:
    story = make_fiction()
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    response = admin_client.post(
        url,
        {**change_token(admin_client, url), "format": FictionFormat.TEXT, "year": 3000,
         "progress": "", "review": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 200
    story.refresh_from_db()
    assert story.year is None


@pytest.mark.django_db
def test_admin_delete_moves_the_story_to_the_trash(admin_client: Client) -> None:
    story = make_fiction()
    admin_client.post(f"/admin/fiction/fiction/{story.pk}/delete/", {"post": "yes"})
    story.refresh_from_db()
    assert story.deleted_at is not None  # in the trash, not deleted for good
    other = make_fiction("Truyện khác")
    admin_client.post(
        "/admin/fiction/fiction/",
        {"action": "delete_selected", "_selected_action": [other.pk], "post": "yes"},
    )
    other.refresh_from_db()
    assert other.deleted_at is not None


@pytest.mark.django_db
def test_admin_lists_live_stories_only(admin_client: Client) -> None:
    shown = make_fiction("Còn")
    gone = make_fiction("Đã xóa")
    vault.trash_entry(gone.pk, mode=PrivacyMode.PRIVATE, now=T0)
    page = admin_client.get("/admin/fiction/fiction/").content.decode()
    assert "Còn" in page
    assert "Đã xóa" not in page
    assert admin_client.get(f"/admin/fiction/fiction/{shown.pk}/change/").status_code == 200


@pytest.mark.django_db
def test_admin_reads_statuses_as_reading(admin_client: Client) -> None:
    make_fiction(work=WorkData(status=ProgressStatus.IN_PROGRESS))
    page = admin_client.get("/admin/fiction/fiction/").content.decode()
    assert 'class="field-status_label">Đang đọc</td>' in page
    assert 'class="field-status_label">Đang xem</td>' not in page


def test_every_status_has_a_story_label() -> None:
    # A new status without a label would make the admin form refuse to save it.
    assert set(STATUS_LABELS) == set(ProgressStatus.values)


@pytest.mark.django_db
def test_admin_refuses_a_name_without_letters(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/fiction/fiction/add/",
        {"name": "???", "format": FictionFormat.TEXT, "progress": "", "review": "",
         "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 200  # a form error, not a 500
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_author_names_are_kept_out_of_autofill(admin_client: Client) -> None:
    page = admin_client.get("/admin/fiction/fiction/add/").content.decode()
    for field in ("name",):
        tag = (
            page.split(f'name="{field}"')[0].rsplit("<input", 1)[1]
            + page.split(f'name="{field}"')[1].split(">", 1)[0]
        )
        assert 'autocomplete="off"' in tag, field


@pytest.mark.django_db
def test_admin_can_add_a_private_story(admin_client: Client) -> None:
    response = admin_client.post(
        "/admin/fiction/fiction/add/",
        {"name": "Riêng CANARY-PRIVATE", "format": FictionFormat.TEXT, "nsfw": "on",
         "progress": "", "review": "", "release_status": "", "status": ""},
    )  # fmt: skip
    assert response.status_code == 302
    story = Fiction.objects.get()
    assert story.nsfw is True
    assert not visible(Fiction.objects.all(), mode=PrivacyMode.PUBLIC).exists()


@pytest.mark.django_db
def test_story_admin_explains_an_out_of_range_year(admin_client: Client) -> None:
    from apps.vault.models import WORK_YEAR_MESSAGE

    response = admin_client.post(
        "/admin/fiction/fiction/add/", {"name": "Truyện thử", "format": "text", "year": 3000}
    )
    assert response.status_code == 200
    assert "Hãy sửa lỗi bên dưới." in response.content.decode()
    assert WORK_YEAR_MESSAGE in response.context["adminform"].form.errors["year"]
    assert not Fiction.objects.exists()


@pytest.mark.django_db
def test_action_and_delete_confirmation_read_in_vietnamese(admin_client: Client) -> None:
    story = make_fiction("Truyện thử")
    page = admin_client.get("/admin/fiction/fiction/").content.decode()
    assert ">Chạy</button>" in page
    confirmation = admin_client.get(f"/admin/fiction/fiction/{story.pk}/delete/").content.decode()
    assert "Bạn có chắc" in confirmation
    assert "Are you sure" not in confirmation
    assert "Yes, I\u2019m sure" not in confirmation
    assert "Take me back" not in confirmation


def _empty_story_post(**extra: object) -> dict[str, object]:
    return {
        "format": FictionFormat.TEXT,
        "progress": "",
        "review": "",
        "release_status": "",
        "status": "",
        "new_run_status": "",
        "new_run_started": "",
        "new_run_ended": "",
        "new_run_note": "",
        **extra,
    }


@pytest.mark.django_db
def test_story_runs_walkthroughs_1_2_and_4(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(datetime(2027, 1, 10, 9, 0, tzinfo=UTC)))
    story = make_fiction("Truyện A")
    url = f"/admin/fiction/fiction/{story.pk}/change/"

    # Empty state shows "—" and the add-run box with its help text and autocomplete="off".
    initial_page = admin_client.get(url)
    html = initial_page.content.decode()
    assert "Các lần đọc" in html
    assert "Thêm một lần đọc" in html
    assert RUN_DATE_HELP in html
    assert "—" in html
    for field in ("new_run_status", "new_run_started", "new_run_ended", "new_run_note"):
        assert f'name="{field}"' in html
        snippet = (
            html.split(f'name="{field}"')[0].rsplit("<", 1)[1]
            + html.split(f'name="{field}"')[1].split(">", 1)[0]
        )
        assert 'autocomplete="off"' in snippet, field
    assert list(initial_page.context["adminform"].form.fields["new_run_status"].choices) == [
        ("", "---------"),
        (RunStatus.IN_PROGRESS, "Đang đọc"),
        (RunStatus.DONE, "Đã đọc"),
        (RunStatus.DROPPED, "Bỏ dở"),
    ]

    # Walk-through 1: read long ago -> returns to the story's own change page.
    res1 = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_story_post(
                new_run_status=RunStatus.DONE,
                new_run_started="2019",
                new_run_ended="05/2020",
                new_run_note="Đọc bản dịch cũ",
            ),
        },
    )
    assert res1.status_code == 302
    assert res1["Location"] == url
    run1 = WorkRun.objects.get(entry=story)
    page1 = admin_client.get(url).content.decode()
    assert "Lần 1: 2019 → 05/2020 · Đã đọc · Đọc bản dịch cũ" in page1
    assert f'href="/admin/vault/workrun/{run1.pk}/change/"' in page1

    # Walk-through 2: reading again, then finish on run's own page and return to story.
    res2 = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_story_post(
                new_run_status=RunStatus.IN_PROGRESS,
                new_run_started="12/12/2026",
            ),
        },
    )
    assert res2.status_code == 302
    run2 = WorkRun.objects.get(entry=story, status=RunStatus.IN_PROGRESS)
    page2 = admin_client.get(url).content.decode()
    assert "Lần 2: từ 12/12/2026 · Đang đọc" in page2
    assert f'href="/admin/vault/workrun/{run2.pk}/change/"' in page2

    run2_url = f"/admin/vault/workrun/{run2.pk}/change/"
    done_res = admin_client.post(
        run2_url,
        {
            **change_token(admin_client, run2_url),
            "status": RunStatus.DONE,
            "started_on": "12/12/2026",
            "ended_on": "03/01/2027",
            "note": "",
        },
    )
    assert done_res.status_code == 302
    assert done_res["Location"] == url
    assert "Lần 2: 12/12/2026 → 03/01/2027 · Đã đọc" in admin_client.get(url).content.decode()

    # Walk-through 4: no idea when -> undated comes first in order ("Lần 1").
    res4 = admin_client.post(
        url,
        {**change_token(admin_client, url), **_empty_story_post(new_run_status=RunStatus.DONE)},
    )
    assert res4.status_code == 302
    assert res4["Location"] == url
    assert "Lần 1: không rõ ngày · Đã đọc" in admin_client.get(url).content.decode()

    # Saving on change page with nothing filled in new-run box leads to list as before.
    res_plain = admin_client.post(
        url, {**change_token(admin_client, url), **_empty_story_post(progress="Chương 1")}
    )
    assert res_plain.status_code == 302
    assert res_plain["Location"] == "/admin/fiction/fiction/"


@pytest.mark.django_db
def test_story_add_creates_story_and_run_in_one_save_or_none_when_blank(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(datetime(2026, 12, 25, 9, 0, tzinfo=UTC)))
    res = admin_client.post(
        "/admin/fiction/fiction/add/",
        _empty_story_post(
            name="Truyện có lần đọc",
            new_run_status=RunStatus.DONE,
            new_run_ended="20/12/2026",
        ),
    )
    assert res.status_code == 302
    story = Fiction.objects.get()
    assert res["Location"] == f"/admin/fiction/fiction/{story.pk}/change/"
    run = WorkRun.objects.get(entry=story)
    assert (run.status, run.ended_on) == (RunStatus.DONE, "2026-12-20")

    # "Lưu và thêm mới" still opens a fresh add form even when a run was added.
    res_another = admin_client.post(
        "/admin/fiction/fiction/add/",
        _empty_story_post(
            name="Truyện thêm mới",
            new_run_status=RunStatus.DONE,
            new_run_ended="20/12/2026",
            _addanother="Lưu và thêm mới",
        ),
    )
    assert res_another.status_code == 302
    assert res_another["Location"] == "/admin/fiction/fiction/add/"
    assert WorkRun.objects.count() == 2

    # Nothing filled in new-run box -> no run created, returns to list as before.
    res_blank = admin_client.post(
        "/admin/fiction/fiction/add/", _empty_story_post(name="Truyện không ghi lần đọc")
    )
    assert res_blank.status_code == 302
    assert res_blank["Location"] == "/admin/fiction/fiction/"
    assert WorkRun.objects.count() == 2


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fields", "error_field", "expected_message"),
    [
        (
            {"new_run_status": RunStatus.DONE, "new_run_started": "2021", "new_run_ended": "2020"},
            "new_run_ended",
            RunDatesReversed.public_message,
        ),
        (
            {"new_run_status": RunStatus.DONE, "new_run_started": "abc"},
            "new_run_started",
            InvalidRunDate.public_message,
        ),
        (
            {"new_run_status": RunStatus.DONE, "new_run_started": "1899"},
            "new_run_started",
            InvalidRunDate.public_message,
        ),
        (
            {"new_run_status": RunStatus.DONE, "new_run_ended": "2027"},
            "new_run_ended",
            InvalidRunDate.public_message,
        ),
        (
            {
                "new_run_status": RunStatus.IN_PROGRESS,
                "new_run_started": "2024",
                "new_run_ended": "2025",
            },
            "new_run_ended",
            OPEN_RUN_HAS_END_MESSAGE,
        ),
        (
            {"new_run_status": "", "new_run_started": "2024", "new_run_note": "Ghi chú"},
            "new_run_status",
            InvalidRun.public_message,
        ),
    ],
)
def test_story_run_errors_keep_input_and_save_nothing_else(
    admin_client: Client,
    monkeypatch: pytest.MonkeyPatch,
    fields: dict[str, str],
    error_field: str,
    expected_message: str,
) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(datetime(2026, 12, 25, 9, 0, tzinfo=UTC)))
    story = make_fiction("Truyện A")
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_story_post(progress="Chương 5", **fields),
        },
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert expected_message in form.errors[error_field]
    for key, typed in fields.items():
        assert form[key].value() == typed
    assert form["progress"].value() == "Chương 5"
    story.refresh_from_db()
    assert story.progress_place is None
    assert not WorkRun.objects.exists()


@pytest.mark.django_db
def test_story_second_open_run_is_refused_and_saves_nothing(
    admin_client: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(vault, "clock", FakeClock(datetime(2026, 12, 25, 9, 0, tzinfo=UTC)))
    story = make_fiction("Truyện A")
    vault.add_run(
        story.pk,
        mode=PrivacyMode.PRIVATE,
        now=T0,
        run=RunData(RunStatus.IN_PROGRESS, started_on="2025"),
    )
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    response = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_empty_story_post(
                progress="Chương 5",
                new_run_status=RunStatus.IN_PROGRESS,
                new_run_started="2026",
            ),
        },
    )
    assert response.status_code == 200
    form = response.context["adminform"].form
    assert SECOND_OPEN_RUN_MESSAGE in form.errors["new_run_status"]
    assert form["new_run_started"].value() == "2026"
    story.refresh_from_db()
    assert story.progress_place is None
    assert WorkRun.objects.filter(entry=story).count() == 1


@pytest.mark.django_db
def test_nsfw_story_keeps_nsfw_box_in_first_fieldset_and_escapes_run_note(
    admin_client: Client,
) -> None:
    story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    vault.add_run(
        story.pk,
        mode=PrivacyMode.PRIVATE,
        now=T0,
        run=RunData(
            RunStatus.DONE,
            ended_on="2024",
            note="<script>alert(1)</script> " + ("x" * 100),
        ),
    )
    page = admin_client.get(f"/admin/fiction/fiction/{story.pk}/change/")
    fieldsets = list(page.context["adminform"])
    assert len(fieldsets) == 2
    first_fields = [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in fieldsets[0]
        for field in line
    ]
    last_fields = [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in fieldsets[-1]
        for field in line
    ]
    assert "nsfw" in first_fields
    assert "nsfw" not in last_fields
    assert fieldsets[-1].name == "Thêm một lần đọc"
    assert last_fields == ["new_run_status", "new_run_started", "new_run_ended", "new_run_note"]

    html = page.content.decode()
    assert "<script>alert(1)</script>" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "…" in html
