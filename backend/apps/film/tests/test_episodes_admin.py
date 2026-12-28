"""Episode admin walk-through, range add, change form, escaping, staleness and filters."""

from __future__ import annotations

import re

import pytest
from django.test import Client

from apps.film import services
from apps.film.models import (
    DUPLICATE_EPISODE_MESSAGE,
    EPISODE_MARKED_HELP,
    EPISODE_NOTE_HELP,
    EPISODE_NOTE_NEEDS_MARK_MESSAGE,
    EPISODE_NUMBERS_FROM_ONE_MESSAGE,
    Episode,
)
from apps.film.tests.factories import make_film
from apps.vault.admin_kit import STALE_DELETE_MESSAGE, STALE_FORM_MESSAGE
from apps.vault.models import SyncChange
from shared.privacy import PrivacyMode
from tests.helpers import change_token, delete_token, make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE


@pytest.fixture
def admin_client() -> Client:
    client = make_owner_client()
    unlock(client)
    return client


@pytest.mark.django_db
def test_walkthrough_3_film_range_of_12_marked_episode_links_and_back_to_film(
    admin_client: Client,
) -> None:
    film = make_film("Mùa hè năm ấy")
    film_url = f"/admin/film/film/{film.pk}/change/"
    add_url = f"/admin/film/episode/add/?film={film.pk}"
    list_url = f"/admin/film/episode/?film={film.pk}"

    # Film page starts with "Tập hay" right after "Nhận xét", then "Tập" with Xem and Thêm tập.
    initial_page = admin_client.get(film_url)
    change_fields = [
        field.field["name"] if isinstance(field.field, dict) else field.field.name
        for line in next(iter(initial_page.context["adminform"]))
        for field in line
    ]
    assert change_fields[change_fields.index("review") : change_fields.index("credits") + 1] == [
        "review",
        "marked_episodes",
        "summary",
        "ideas",
        "arcs",
        "ai_summaries",
        "episodes",
        "credits",
    ]
    initial_html = initial_page.content.decode()
    assert "Tập hay" in initial_html
    assert f'href="{list_url}">Xem</a>' in initial_html
    assert f'href="{add_url}">Thêm tập</a>' in initial_html

    # Range of 12 episodes -> redirects back to film with "Đã thêm 12 tập."
    added = admin_client.post(
        add_url,
        {"film": str(film.pk), "season": "1", "first": "1", "last": "12"},
        follow=True,
    )
    assert added.redirect_chain == [(film_url, 302)]
    assert "Đã thêm 12 tập." in added.content.decode()
    assert "<p>Mùa 1: 12 tập</p>" in added.content.decode()
    assert Episode.objects.filter(film=film, season=1).count() == 12

    # Edit episode 3: title, mark, note -> returns to film and shows under "Tập hay".
    ep3 = Episode.objects.get(film=film, season=1, number=3)
    ep3_url = f"/admin/film/episode/{ep3.pk}/change/"
    edited = admin_client.post(
        ep3_url,
        {
            **change_token(admin_client, ep3_url),
            "season": "1",
            "number": "3",
            "title": "Cơn mưa chiều",
            "marked": "on",
            "note": "Cảnh chạy dưới mưa",
            "summary": "",
        },
    )
    assert edited.status_code == 302
    assert edited["Location"] == film_url

    # Edit episode 5 with <b> in title and note (note auto-marks even with marked unticked).
    ep5 = Episode.objects.get(film=film, season=1, number=5)
    ep5_url = f"/admin/film/episode/{ep5.pk}/change/"
    edited5 = admin_client.post(
        ep5_url,
        {
            **change_token(admin_client, ep5_url),
            "season": "1",
            "number": "5",
            "title": "<b>Đậm</b>",
            "marked": "",
            "note": "<b>Ghi chú</b>",
            "summary": "",
        },
    )
    assert edited5.status_code == 302
    assert edited5["Location"] == film_url

    html = admin_client.get(film_url).content.decode()
    assert f'href="{ep3_url}">Mùa 1 tập 3 · Cơn mưa chiều: Cảnh chạy dưới mưa</a>' in html
    assert "<p>Mùa 1: 12 tập · 2 có ghi chép</p>" in html
    assert "<b>Đậm</b>" not in html
    assert "<b>Ghi chú</b>" not in html
    assert "&lt;b&gt;Đậm&lt;/b&gt;" in html
    assert "&lt;b&gt;Ghi chú&lt;/b&gt;" in html

    # Deleting an episode returns to the film.
    del_url = f"/admin/film/episode/{ep3.pk}/delete/"
    deleted = admin_client.post(del_url, {**delete_token(admin_client, del_url), "post": "yes"})
    assert deleted.status_code == 302
    assert deleted["Location"] == film_url
    assert not Episode.objects.filter(pk=ep3.pk).exists()


@pytest.mark.django_db
def test_range_add_one_alone_nothing_new_addanother_and_refused_keeps_input(
    admin_client: Client,
) -> None:
    film = make_film("Phim thêm tập")
    film_url = f"/admin/film/film/{film.pk}/change/"
    add_url = f"/admin/film/episode/add/?film={film.pk}"

    # One episode alone (Đến tập left blank) + "Lưu và thêm mới" keeps film pre-selected.
    one = admin_client.post(
        add_url,
        {
            "film": str(film.pk),
            "season": "1",
            "first": "1",
            "last": "",
            "_addanother": "Lưu và thêm mới",
        },
        follow=True,
    )
    assert one.redirect_chain == [(add_url, 302)]
    assert "Đã thêm 1 tập." in one.content.decode()
    assert Episode.objects.filter(film=film, season=1, number=1).exists()

    # Nothing new in the range -> no write, exact message, back to film.
    nothing = admin_client.post(
        add_url,
        {"film": str(film.pk), "season": "1", "first": "1", "last": "1"},
        follow=True,
    )
    assert nothing.redirect_chain == [(film_url, 302)]
    assert "Phim đã có các tập này rồi." in nothing.content.decode()
    assert Episode.objects.filter(film=film).count() == 1

    # Refused range keeps what was typed and shows exact error.
    range_error = (
        "Mùa và số tập bắt đầu từ 1; tập đầu không lớn hơn tập cuối; mỗi lần thêm tối đa 500 tập."
    )
    for season, first, last in (("1", "5", "2"), ("1", "1", "501"), ("0", "1", "2")):
        bad = admin_client.post(
            add_url,
            {"film": str(film.pk), "season": season, "first": first, "last": last},
        )
        assert bad.status_code == 200
        form = bad.context["adminform"].form
        assert range_error in bad.content.decode()
        assert form["season"].value() == season
        assert form["first"].value() == first
        assert form["last"].value() == last

    # 5000-digit inputs refused without 500.
    huge = "9" * 5000
    huge_res = admin_client.post(
        add_url,
        {"film": str(film.pk), "season": huge, "first": huge, "last": huge},
    )
    assert huge_res.status_code == 200
    assert range_error in huge_res.content.decode()


@pytest.mark.django_db
def test_episode_change_stale_errors_labels_enter_saves_and_list_filters(
    admin_client: Client,
) -> None:
    film = make_film("Phim sửa tập")
    other = make_film("Phim khác")
    [ep1, ep2] = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=2)
    services.update_episode(ep1.pk, mode=PRIVATE, changes={"note": "Đoạn hay"})
    services.add_episodes(other.pk, mode=PRIVATE, season=1, first=1, last=1)
    other_ep = Episode.objects.get(film=other)
    services.update_episode(other_ep.pk, mode=PRIVATE, changes={"marked": True})

    # Labels in Vietnamese and Enter saves (first submit is _save) on both add and change pages.
    add_page = admin_client.get(f"/admin/film/episode/add/?film={film.pk}")
    assert add_page.status_code == 200
    add_fields = add_page.context["adminform"].form.fields
    assert (
        add_fields["film"].label,
        add_fields["season"].label,
        add_fields["first"].label,
        add_fields["last"].label,
    ) == ("Phim", "Mùa", "Từ tập", "Đến tập")
    add_html = add_page.content.decode()
    assert "Ví dụ: 12. Để trống nếu chỉ thêm một tập." in add_html
    assert ">Film:<" not in add_html

    ep1_url = f"/admin/film/episode/{ep1.pk}/change/"
    change_page = admin_client.get(ep1_url)
    assert change_page.status_code == 200
    change_fields = change_page.context["adminform"].form.fields
    assert (
        change_fields["season"].label,
        change_fields["number"].label,
        change_fields["title"].label,
        change_fields["marked"].label,
        change_fields["note"].label,
        change_fields["summary"].label,
    ) == ("Mùa", "Số tập", "Tên tập", "Có đoạn hay", "Ghi chú", "Tóm tắt")
    change_html = change_page.content.decode()
    assert EPISODE_MARKED_HELP in change_html
    assert EPISODE_NOTE_HELP in change_html

    for html in (add_html, change_html):
        form_match = re.search(r'<form[^>]*id="episode_form"[^>]*>.*?</form>', html, re.DOTALL)
        assert form_match is not None
        submits = re.findall(r'<input\b[^>]*type="submit"[^>]*>', form_match.group(0))
        assert submits
        assert 'name="_save"' in submits[0]

    # Duplicate season/number on change refused keeping typed input.
    ep2_url = f"/admin/film/episode/{ep2.pk}/change/"
    dup = admin_client.post(
        ep2_url,
        {
            **change_token(admin_client, ep2_url),
            "season": "1",
            "number": "1",
            "title": "Giữ nguyên tên",
            "marked": "",
            "note": "",
            "summary": "",
        },
    )
    assert dup.status_code == 200
    assert DUPLICATE_EPISODE_MESSAGE in dup.content.decode()
    assert dup.context["adminform"].form["title"].value() == "Giữ nguyên tên"

    # Season or number 0 on change refused.
    zero = admin_client.post(
        ep2_url,
        {
            **change_token(admin_client, ep2_url),
            "season": "0",
            "number": "2",
            "title": "",
            "marked": "",
            "note": "",
            "summary": "",
        },
    )
    assert zero.status_code == 200
    assert EPISODE_NUMBERS_FROM_ONE_MESSAGE in zero.context["adminform"].form.errors["season"]

    # Unmarking while a note stands refused.
    unmark = admin_client.post(
        ep1_url,
        {
            **change_token(admin_client, ep1_url),
            "season": "1",
            "number": "1",
            "title": "",
            "marked": "",
            "note": "Đoạn hay",
            "summary": "",
        },
    )
    assert unmark.status_code == 200
    assert EPISODE_NOTE_NEEDS_MARK_MESSAGE in unmark.context["adminform"].form.errors["marked"]

    # Stale change form refused.
    stale_token = change_token(admin_client, ep1_url)
    services.update_episode(ep1.pk, mode=PRIVATE, changes={"title": "Đã sửa nơi khác"})
    stale_res = admin_client.post(
        ep1_url,
        {
            **stale_token,
            "season": "1",
            "number": "1",
            "title": "Ghi đè cũ",
            "marked": "on",
            "note": "Đoạn hay",
            "summary": "",
        },
    )
    assert stale_res.status_code == 200
    assert STALE_FORM_MESSAGE in stale_res.content.decode()
    ep1.refresh_from_db()
    assert ep1.title == "Đã sửa nơi khác"

    # Stale delete refused.
    del_url = f"/admin/film/episode/{ep1.pk}/delete/"
    stale_del = delete_token(admin_client, del_url)
    services.update_episode(ep1.pk, mode=PRIVATE, changes={"title": "Mới hơn nữa"})
    stale_del_res = admin_client.post(del_url, {**stale_del, "post": "yes"}, follow=True)
    assert STALE_DELETE_MESSAGE in stale_del_res.content.decode()
    assert Episode.objects.filter(pk=ep1.pk).exists()

    # Filters: film and marked.
    by_film = admin_client.get(f"/admin/film/episode/?film={film.pk}")
    assert by_film.status_code == 200
    assert [e.pk for e in by_film.context["cl"].result_list] == [ep1.pk, ep2.pk]
    marked_only = admin_client.get(f"/admin/film/episode/?film={film.pk}&marked__exact=1")
    assert marked_only.status_code == 200
    assert [e.pk for e in marked_only.context["cl"].result_list] == [ep1.pk]


@pytest.mark.django_db
def test_episode_admin_saving_unchanged_multiline_crlf_writes_nothing(
    admin_client: Client,
) -> None:
    film = make_film("Phim xuống dòng")
    [ep] = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=1)
    patched = admin_client.patch(
        f"/api/episodes/{ep.pk}",
        data='{"title": "Tập một", "note": "a\\nb", "summary": "x\\ny"}',
        content_type="application/json",
    )
    assert patched.status_code == 200
    ep.refresh_from_db()
    rev_before = ep.rev
    outbox_before = SyncChange.objects.filter(entity_id=ep.pk).count()

    url = f"/admin/film/episode/{ep.pk}/change/"
    saved = admin_client.post(
        url,
        {
            **change_token(admin_client, url),
            "season": "1",
            "number": "1",
            "title": "Tập một",
            "marked": "on",
            "note": "a\r\nb",
            "summary": "x\r\ny",
        },
    )
    assert saved.status_code == 302
    ep.refresh_from_db()
    assert (ep.note, ep.summary, ep.rev) == ("a\nb", "x\ny", rev_before)
    assert SyncChange.objects.filter(entity_id=ep.pk).count() == outbox_before
