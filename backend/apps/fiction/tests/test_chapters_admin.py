"""Admin walk-throughs 1-5, ChapterAdmin, escaping, staleness and 20 000 chapters."""

from __future__ import annotations

import re
from decimal import Decimal

import pytest
from django.test import Client

from apps.fiction import selectors, services
from apps.fiction.models import (
    CHAPTER_NUMBER_MESSAGE,
    PROGRESS_MESSAGE,
    VOLUME_CHAPTERS_MESSAGE,
    VOLUME_MESSAGE,
    Chapter,
    ChapterKind,
    FictionFormat,
)
from apps.fiction.tests.factories import T0, make_fiction
from apps.vault.admin_kit import STALE_FORM_MESSAGE
from apps.vault.models import NameLanguage, SyncChange
from apps.vault.services import NewName
from shared.privacy import PrivacyMode
from shared.work_place import Place, PlaceKind
from tests.helpers import change_token, delete_token, make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


def _story_post(**extra: object) -> dict[str, object]:
    return {
        "format": FictionFormat.TEXT,
        "chapter_count": "",
        "volume_chapters": "",
        "status": "",
        "progress": "",
        "release_status": "",
        "year": "",
        "country": "",
        "original_language": "",
        "review": "",
        "new_run_status": "",
        "new_run_started": "",
        "new_run_ended": "",
        "new_run_note": "",
        **extra,
    }


@pytest.mark.django_db
def test_walkthrough_1_reading_on_select_and_next_button(admin_client: Client) -> None:
    story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Kiếm Mộng Giang Hồ", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=120,
    )
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    page = admin_client.get(url)
    html = page.content.decode()
    assert "Chưa chọn" in html
    assert "Chương 1" in html
    assert "Chương 120" in html
    assert 'value="Sang chương tiếp theo"' in html
    assert "120 chương" in html
    assert "Chưa thấy chương cần chọn, ví dụ 15.5? Bấm “Thêm chương” trước." in html

    # The first submit button in the story's form must stay normal Save, not "_next_chapter".
    form_match = re.search(r'<form[^>]*id="fiction_form"[^>]*>.*?</form>', html, re.DOTALL)
    assert form_match is not None
    submits = re.findall(r'<input\b[^>]*type="submit"[^>]*>', form_match.group(0))
    assert len(submits) >= 2
    assert 'name="_next_chapter"' not in submits[0]
    assert 'name="_save"' in submits[0]
    assert any('name="_next_chapter"' in tag for tag in submits[1:])

    # Pick Chương 15 and save.
    saved = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_story_post(chapter_count="120", progress="Chương 15"),
        },
    )
    assert saved.status_code == 302
    story.refresh_from_db()
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("15"))

    # Next evening: button "Sang chương tiếp theo" saves the page and moves to Chương 16.
    moved = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_story_post(chapter_count="120", progress="Chương 15", review="Đang hấp dẫn"),
            "_next_chapter": "Sang chương tiếp theo",
        },
        follow=True,
    )
    assert moved.redirect_chain == [(url, 302)]
    assert "Tiến độ: Chương 16." in moved.content.decode()
    story.refresh_from_db()
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("16"))
    assert story.review == "Đang hấp dẫn"

    # Invalid form moves nothing and keeps typed input.
    bad = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_story_post(chapter_count="120", progress="Chương 16", year="3000"),
            "_next_chapter": "Sang chương tiếp theo",
        },
    )
    assert bad.status_code == 200
    assert bad.context["adminform"].form["year"].value() == "3000"
    story.refresh_from_db()
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("16"))

    # At the end: page is saved and the message is shown.
    services.update_fiction(
        story.pk,
        mode=PRIVATE,
        now=T0,
        changes={"progress": Place(0, PlaceKind.CHAPTER, Decimal("120"))},
    )
    at_end = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_story_post(chapter_count="120", progress="Chương 120", review="Hết danh sách"),
            "_next_chapter": "Sang chương tiếp theo",
        },
        follow=True,
    )
    assert at_end.redirect_chain == [(url, 302)]
    assert services.AtLastChapter.public_message in at_end.content.decode()
    story.refresh_from_db()
    assert story.review == "Hết danh sách"
    assert story.progress_place == Place(0, PlaceKind.CHAPTER, Decimal("120"))


@pytest.mark.django_db
def test_walkthrough_2_unknown_count_typed_field_even_with_row_12(admin_client: Client) -> None:
    story = make_fiction("Truyện chưa rõ số chương")
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    html = admin_client.get(url).content.decode()
    assert "Chưa có chương nào" in html
    assert (
        "Ví dụ: 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2. "
        "Điền Số chương thì chọn được từ danh sách." in html
    )

    # Even with a row for chapter 12, the field stays typed.
    services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("12"), note="Hay")
    page = admin_client.get(url)
    assert '<input type="text" name="progress"' in page.content.decode()

    for typed, expected in (
        ("15", Place(0, PlaceKind.CHAPTER, Decimal("15"))),
        ("15.5", Place(0, PlaceKind.CHAPTER, Decimal("15.5"))),
        ("Ngoại truyện 2", Place(0, PlaceKind.EXTRA, Decimal("2"))),
    ):
        res = admin_client.post(
            url, {**change_token(admin_client, url), **_story_post(progress=typed)}
        )
        assert res.status_code == 302
        story.refresh_from_db()
        assert story.progress_place == expected

    # Unreadable progress refused; typed text stays.
    bad = admin_client.post(
        url, {**change_token(admin_client, url), **_story_post(progress="linh tinh")}
    )
    assert bad.status_code == 200
    form = bad.context["adminform"].form
    assert services.InvalidProgress.public_message in form.errors["progress"]
    assert form["progress"].value() == "linh tinh"


@pytest.mark.django_db
def test_walkthrough_3_and_4_add_marked_and_side_chapters_back_to_story_and_escaping(
    admin_client: Client,
) -> None:
    story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Kiếm Mộng Giang Hồ", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=20,
    )
    story_url = f"/admin/fiction/fiction/{story.pk}/change/"
    assert "—" in admin_client.get(story_url).content.decode()

    add_url = f"/admin/fiction/chapter/add/?story={story.pk}"
    added = admin_client.post(
        add_url,
        {
            "story": str(story.pk),
            "volume": "",
            "kind": ChapterKind.CHAPTER,
            "number": "12",
            "title": "Đại chiến Hắc Phong",
            "marked": "on",
            "note": "Cảnh đấu kiếm trong mưa",
            "summary": "",
        },
    )
    assert added.status_code == 302
    assert added["Location"] == story_url

    # Add 15.5 with "Lưu và thêm mới" -> keeps story chosen.
    add_another = admin_client.post(
        add_url,
        {
            "story": str(story.pk),
            "volume": "",
            "kind": ChapterKind.CHAPTER,
            "number": "15.5",
            "title": "<b>Đậm</b>",
            "marked": "",
            "note": "<b>Ghi chú</b>",  # auto-marks even when unticked
            "summary": "",
            "_addanother": "Lưu và thêm mới",
        },
    )
    assert add_another.status_code == 302
    assert add_another["Location"] == add_url

    # Add side story Ngoại truyện 1.
    extra_res = admin_client.post(
        add_url,
        {
            "story": str(story.pk),
            "volume": "",
            "kind": ChapterKind.EXTRA,
            "number": "1",
            "title": "",
            "marked": "",
            "note": "",
            "summary": "",
        },
    )
    assert extra_res.status_code == 302
    assert extra_res["Location"] == story_url

    html = admin_client.get(story_url).content.decode()
    assert "Chương 12 · Đại chiến Hắc Phong: Cảnh đấu kiếm trong mưa" in html
    assert "20 chương · 2 có ghi chép" in html
    # <b> in name and note escaped.
    assert "<b>Đậm</b>" not in html
    assert "<b>Ghi chú</b>" not in html
    assert "&lt;b&gt;Đậm&lt;/b&gt;" in html
    assert "&lt;b&gt;Ghi chú&lt;/b&gt;" in html
    # 15.5 between 15 and 16, Ngoại truyện 1 after 20 in progress select.
    choices = [
        value
        for value, _ in admin_client.get(story_url)
        .context["adminform"]
        .form.fields["progress"]
        .choices
    ]
    assert choices[choices.index("Chương 15") : choices.index("Chương 16") + 1] == [
        "Chương 15",
        "Chương 15.5",
        "Chương 16",
    ]
    assert choices[-2:] == ["Chương 20", "Ngoại truyện 1"]

    # Deleting a chapter returns to the story.
    c12 = Chapter.objects.get(story=story, number=Decimal("12"))
    del_url = f"/admin/fiction/chapter/{c12.pk}/delete/"
    deleted = admin_client.post(del_url, {**delete_token(admin_client, del_url), "post": "yes"})
    assert deleted.status_code == 302
    assert deleted["Location"] == story_url
    assert not Chapter.objects.filter(pk=c12.pk).exists()


@pytest.mark.django_db
def test_walkthrough_5_volumes_and_chapter_summary_and_next_across_volumes(
    admin_client: Client,
) -> None:
    story = make_fiction("Truyện nhiều quyển")
    url = f"/admin/fiction/fiction/{story.pk}/change/"
    res = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_story_post(volume_chapters="12, 10, 15"),
        },
    )
    assert res.status_code == 302
    story.refresh_from_db()
    assert story.chapter_count == 37

    for n in range(1, 9):
        services.add_chapter(
            story.pk, mode=PRIVATE, volume=1, number=Decimal(n), title=f"Chương {n}"
        )

    page = admin_client.get(url)
    html = page.content.decode()
    assert "3 quyển · 37 chương · 8 có ghi chép" in html
    assert "Quyển 1, chương 1" in html
    assert "Quyển 3, chương 15" in html

    # From Quyển 1, chương 12 -> Quyển 2, chương 1
    moved = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_story_post(
                chapter_count="37",
                volume_chapters="12, 10, 15",
                progress="Quyển 1, chương 12",
            ),
            "_next_chapter": "Sang chương tiếp theo",
        },
        follow=True,
    )
    assert "Tiến độ: Quyển 2, chương 1." in moved.content.decode()

    # Volume 4 comes out: 12, 10, 15, 8 -> chapter_count becomes 45.
    res4 = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            **_story_post(
                chapter_count="37",
                volume_chapters="12, 10, 15, 8",
                progress="Quyển 2, chương 1",
            ),
        },
    )
    assert res4.status_code == 302
    story.refresh_from_db()
    assert story.chapter_count == 45


@pytest.mark.django_db
def test_chapter_admin_stale_form_refused_and_progress_outside_list_stays_in_select(
    admin_client: Client,
) -> None:
    story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Kiểm tra cũ", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=10,
        progress=Place(0, PlaceKind.CHAPTER, Decimal("15")),  # outside 1..10
    )
    story_url = f"/admin/fiction/fiction/{story.pk}/change/"
    choices = [
        v
        for v, _ in admin_client.get(story_url).context["adminform"].form.fields["progress"].choices
    ]
    assert "Chương 15" in choices

    chapter = services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("2"), title="Ban đầu")
    ch_url = f"/admin/fiction/chapter/{chapter.pk}/change/"
    stale = change_token(admin_client, ch_url)
    services.update_chapter(chapter.pk, mode=PRIVATE, changes={"title": "Đã đổi nơi khác"})

    refused = admin_client.post(
        ch_url,
        {
            **stale,
            "volume": "",
            "kind": ChapterKind.CHAPTER,
            "number": "2",
            "title": "Bản cũ ghi đè",
            "marked": "",
            "note": "",
            "summary": "",
        },
    )
    assert refused.status_code == 200
    assert STALE_FORM_MESSAGE in refused.content.decode()
    chapter.refresh_from_db()
    assert chapter.title == "Đã đổi nơi khác"


@pytest.mark.django_db
def test_story_page_with_20000_chapters_opens(admin_client: Client) -> None:
    story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Truyện dài", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=20_000,
        progress=Place(0, PlaceKind.CHAPTER, Decimal("19999")),
    )
    res = admin_client.get(f"/admin/fiction/fiction/{story.pk}/change/")
    assert res.status_code == 200
    html = res.content.decode()
    assert "20000 chương" in html
    assert "Chương 20000" in html


@pytest.mark.django_db
def test_chapter_admin_edit_errors_keep_input_and_list_filters_work(admin_client: Client) -> None:
    story = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Truyện lọc", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=120,
    )
    for n in range(1, 9):
        services.add_chapter(
            story.pk,
            mode=PRIVATE,
            number=Decimal(n),
            title=f"Chương {n}",
            marked=True if n == 2 else None,
            note="Đoạn hay" if n == 1 else "",
        )
    other_story = make_fiction("Truyện khác")
    services.add_chapter(
        other_story.pk,
        mode=PRIVATE,
        number=Decimal("1"),
        title="Chương truyện khác",
        marked=True,
    )
    story_url = f"/admin/fiction/fiction/{story.pk}/change/"
    assert "120 chương · 8 có ghi chép" in admin_client.get(story_url).content.decode()

    # Duplicate chapter on add keeps typed input and shows exact error.
    add_url = f"/admin/fiction/chapter/add/?story={story.pk}"
    dup = admin_client.post(
        add_url,
        {
            "story": str(story.pk),
            "volume": "",
            "kind": ChapterKind.CHAPTER,
            "number": "1",
            "title": "Tên giữ lại",
            "marked": "",
            "note": "",
            "summary": "",
        },
    )
    assert dup.status_code == 200
    assert services.DuplicateChapter.public_message in dup.content.decode()
    assert dup.context["adminform"].form["title"].value() == "Tên giữ lại"

    # Unmarking while a note stands is refused; clearing note with mark off returns to story.
    c1 = Chapter.objects.get(story=story, number=Decimal("1"))
    c1_url = f"/admin/fiction/chapter/{c1.pk}/change/"
    refused = admin_client.post(
        c1_url,
        {
            **change_token(admin_client, c1_url),
            "volume": "",
            "kind": ChapterKind.CHAPTER,
            "number": "1",
            "title": "Chương 1",
            "marked": "",
            "note": "Đoạn hay",
            "summary": "",
        },
    )
    assert refused.status_code == 200
    assert (
        services.ChapterNoteNeedsMark.public_message
        in refused.context["adminform"].form.errors["marked"]
    )

    cleared = admin_client.post(
        c1_url,
        {
            **change_token(admin_client, c1_url),
            "volume": "",
            "kind": ChapterKind.CHAPTER,
            "number": "1",
            "title": "Chương 1 đổi",
            "marked": "",
            "note": "",
            "summary": "",
        },
    )
    assert cleared.status_code == 302
    assert cleared["Location"] == story_url
    c1.refresh_from_db()
    assert (c1.title, c1.marked, c1.note) == ("Chương 1 đổi", False, "")

    # Story and marked filters on ChapterAdmin changelist.
    filtered = admin_client.get(f"/admin/fiction/chapter/?story={story.pk}")
    assert filtered.status_code == 200
    filtered_rows = list(filtered.context["cl"].result_list)
    assert len(filtered_rows) == 8
    assert {chapter.story_id for chapter in filtered_rows} == {story.pk}
    marked_only = admin_client.get(f"/admin/fiction/chapter/?story={story.pk}&marked__exact=1")
    assert marked_only.status_code == 200
    marked_rows = list(marked_only.context["cl"].result_list)
    assert [(chapter.story_id, chapter.number) for chapter in marked_rows] == [
        (story.pk, Decimal("2"))
    ]


@pytest.mark.django_db
def test_chapter_add_page_labels_story_picker_in_vietnamese(admin_client: Client) -> None:
    response = admin_client.get("/admin/fiction/chapter/add/")
    assert response.status_code == 200
    assert response.context["adminform"].form.fields["story"].label == "Truyện"
    html = response.content.decode()
    assert "Truyện:" in html
    assert ">Story:<" not in html


@pytest.mark.django_db
def test_story_and_chapter_admin_refuse_5000_digit_inputs_without_500(
    admin_client: Client,
) -> None:
    story = make_fiction("Truyện số rất dài")
    story_url = f"/admin/fiction/fiction/{story.pk}/change/"
    chapter_add_url = f"/admin/fiction/chapter/add/?story={story.pk}"

    for huge in ("9" * 5000, ("0" * 5000) + "1"):
        vol_res = admin_client.post(
            story_url,
            {**change_token(admin_client, story_url), **_story_post(volume_chapters=huge)},
        )
        assert vol_res.status_code == 200
        assert (
            VOLUME_CHAPTERS_MESSAGE in vol_res.context["adminform"].form.errors["volume_chapters"]
        )

        for bad_progress in (huge, f"Quyển {huge}, chương 1"):
            prog_res = admin_client.post(
                story_url,
                {**change_token(admin_client, story_url), **_story_post(progress=bad_progress)},
            )
            assert prog_res.status_code == 200
            assert PROGRESS_MESSAGE in prog_res.context["adminform"].form.errors["progress"]

        num_res = admin_client.post(
            chapter_add_url,
            {
                "story": str(story.pk),
                "volume": "",
                "kind": ChapterKind.CHAPTER,
                "number": huge,
                "title": "",
                "marked": "",
                "note": "",
                "summary": "",
            },
        )
        assert num_res.status_code == 200
        assert CHAPTER_NUMBER_MESSAGE in num_res.context["adminform"].form.errors["number"]

        ch_vol_res = admin_client.post(
            chapter_add_url,
            {
                "story": str(story.pk),
                "volume": huge,
                "kind": ChapterKind.CHAPTER,
                "number": "1",
                "title": "",
                "marked": "",
                "note": "",
                "summary": "",
            },
        )
        assert ch_vol_res.status_code == 200
        assert VOLUME_MESSAGE in ch_vol_res.context["adminform"].form.errors["volume"]


@pytest.mark.django_db
def test_story_chapters_summary_counts_only_chapters_with_content(admin_client: Client) -> None:
    # No count and no rows -> "Chưa có chương nào".
    no_count = make_fiction("Chưa có số chương")
    no_count_url = f"/admin/fiction/fiction/{no_count.pk}/change/"
    assert "Chưa có chương nào" in admin_client.get(no_count_url).content.decode()

    # Blank rows with no count -> "{n} chương", never "có ghi chép" or "ngoài danh sách".
    services.add_chapter(no_count.pk, mode=PRIVATE, number=Decimal("15.5"))
    services.add_chapter(no_count.pk, mode=PRIVATE, kind=ChapterKind.EXTRA, number=Decimal("1"))
    assert selectors.chapter_counts(no_count.pk, mode=PRIVATE) == (2, 0)
    blank_html = admin_client.get(no_count_url).content.decode()
    assert "<p>2 chương</p>" in blank_html
    assert "có ghi chép" not in blank_html
    assert "ngoài danh sách" not in blank_html

    # Adding a noted chapter beside blank rows on a story without a count -> "1 có ghi chép".
    services.add_chapter(no_count.pk, mode=PRIVATE, number=Decimal("12"), note="Đáng nhớ")
    assert selectors.chapter_counts(no_count.pk, mode=PRIVATE) == (3, 1)
    assert "<p>1 có ghi chép</p>" in admin_client.get(no_count_url).content.decode()

    # Count with blank rows only -> omits "có ghi chép".
    counted = services.create_fiction(
        mode=PRIVATE,
        now=T0,
        names=[NewName("Có số chương", NameLanguage.VI)],
        format=FictionFormat.TEXT,
        chapter_count=20,
    )
    counted_url = f"/admin/fiction/fiction/{counted.pk}/change/"
    services.add_chapter(counted.pk, mode=PRIVATE, number=Decimal("1"))
    services.add_chapter(counted.pk, mode=PRIVATE, kind=ChapterKind.EXTRA, number=Decimal("1"))
    counted_blank_html = admin_client.get(counted_url).content.decode()
    assert "<p>20 chương</p>" in counted_blank_html
    assert "có ghi chép" not in counted_blank_html

    # Side chapter without content beside one with a note -> counts only the noted chapter.
    services.add_chapter(counted.pk, mode=PRIVATE, number=Decimal("2"), note="Đoạn hay")
    assert selectors.chapter_counts(counted.pk, mode=PRIVATE) == (3, 1)
    assert "<p>20 chương · 1 có ghi chép</p>" in admin_client.get(counted_url).content.decode()

    # Each of the four fields alone counts as 1 "có ghi chép".
    for field_name, kwargs in (
        ("title", {"title": "Chỉ có tên"}),
        ("marked", {"marked": True}),
        ("note", {"note": "Chỉ có ghi chú"}),
        ("summary", {"summary": "Chỉ có tóm tắt"}),
    ):
        story = services.create_fiction(
            mode=PRIVATE,
            now=T0,
            names=[NewName(f"Truyện {field_name}", NameLanguage.VI)],
            format=FictionFormat.TEXT,
            chapter_count=10,
        )
        services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("1"))  # blank row
        services.add_chapter(story.pk, mode=PRIVATE, number=Decimal("2"), **kwargs)
        assert selectors.chapter_counts(story.pk, mode=PRIVATE) == (2, 1), field_name
        html = admin_client.get(f"/admin/fiction/fiction/{story.pk}/change/").content.decode()
        assert "<p>10 chương · 1 có ghi chép</p>" in html, field_name


@pytest.mark.django_db
def test_chapter_admin_saving_unchanged_multiline_crlf_writes_nothing(
    admin_client: Client,
) -> None:
    story = make_fiction("Truyện xuống dòng")
    created = admin_client.post(
        f"/api/fiction/{story.pk}/chapters",
        data='{"number": 1, "title": "Chương một", "note": "a\\nb", "summary": "x\\ny"}',
        content_type="application/json",
    )
    assert created.status_code == 201
    chapter = Chapter.objects.get(pk=created.json()["id"])
    rev_before = chapter.rev
    outbox_before = SyncChange.objects.filter(entity_id=chapter.pk).count()

    url = f"/admin/fiction/chapter/{chapter.pk}/change/"
    saved = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "volume": "",
            "kind": ChapterKind.CHAPTER,
            "number": "1",
            "title": "Chương một",
            "marked": "on",
            "note": "a\r\nb",
            "summary": "x\r\ny",
        },
    )
    assert saved.status_code == 302
    chapter.refresh_from_db()
    assert (chapter.note, chapter.summary, chapter.rev) == ("a\nb", "x\ny", rev_before)
    assert SyncChange.objects.filter(entity_id=chapter.pk).count() == outbox_before
