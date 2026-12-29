"""The shared admin pieces with and without the PIN: the NSFW box, column and filter, and
the tag pages (docs/plans/nsfw-3a-admin.md → Entry pages)."""

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode

import pytest
from django.apps import apps
from django.test import Client

from apps.collection.tests.factories import make_collection
from apps.fiction.models import Chapter, ChapterKind, FictionFormat
from apps.fiction.services import add_chapter
from apps.fiction.tests.factories import make_fiction
from apps.film.models import Episode, FilmFormat, FilmStyle
from apps.film.services import add_episodes, update_episode, update_film
from apps.film.tests.factories import make_film
from apps.knowledge.tests.factories import make_note
from apps.people.models import PersonRole
from apps.people.tests.factories import make_account, make_person, tiktok
from apps.vault import services
from apps.vault.models import Entry, EntryTag, SyncChange, Tag, TagGroup, WorkArc
from apps.vault.tests.factories import force_nsfw
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import change_token, delete_token, make_owner_client, unlock

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
NSFW_HIDDEN = "Tag CANARY-PRIVATE"
BOX = 'name="nsfw"'
COLUMN = "column-nsfw_mark"


@dataclass(frozen=True)
class Page:
    path: str
    normal: Entry
    hidden: Entry


@pytest.fixture
def client() -> Client:
    return make_owner_client()


@pytest.fixture(params=["fiction", "film", "person", "account", "collection"])
def page(request: pytest.FixtureRequest) -> Page:
    match request.param:
        case "fiction":
            return Page(
                "/admin/fiction/fiction/",
                make_fiction("Truyện thường"),
                make_fiction("Truyện CANARY-PRIVATE", nsfw=True),
            )
        case "film":
            return Page(
                "/admin/film/film/",
                make_film("Phim thường"),
                make_film("Phim CANARY-PRIVATE", nsfw=True),
            )
        case "person":
            return Page(
                "/admin/people/person/",
                make_person("Người thường"),
                make_person("Người CANARY-PRIVATE", nsfw=True),
            )
        case "collection":
            return Page(
                "/admin/collection/collection/",
                make_collection("Bộ thường"),
                make_collection("Bộ CANARY-PRIVATE", nsfw=True),
            )
        case _:
            return Page(
                "/admin/people/account/",
                make_account("Kênh thường"),
                make_account("Kênh CANARY-PRIVATE", handle="canary_private", nsfw=True),
            )


def _html(client: Client, path: str, **query: Any) -> str:
    response = client.get(path, query)
    assert response.status_code == 200, path
    return str(response.content.decode())


@pytest.mark.django_db
def test_nsfw_box_column_and_filter_need_the_pin(client: Client, page: Page) -> None:
    changelist = _html(client, page.path)
    assert str(page.normal.pk) in changelist
    assert str(page.hidden.pk) not in changelist
    assert COLUMN not in changelist
    assert "nsfw__exact" not in changelist
    for path in (f"{page.path}add/", f"{page.path}{page.normal.pk}/change/"):
        assert BOX not in _html(client, path)

    unlock(client)
    changelist = _html(client, page.path)
    assert str(page.hidden.pk) in changelist
    assert changelist.count("✓") == 1
    assert COLUMN in changelist
    assert "?nsfw__exact=1" in changelist
    for path in (f"{page.path}add/", f"{page.path}{page.normal.pk}/change/"):
        assert BOX in _html(client, path)
    only_nsfw = _html(client, page.path, nsfw__exact="1")
    assert str(page.hidden.pk) in only_nsfw
    assert str(page.normal.pk) not in only_nsfw
    only_normal = _html(client, page.path, nsfw__exact="0")
    assert str(page.hidden.pk) not in only_normal
    assert str(page.normal.pk) in only_normal


@pytest.mark.django_db
def test_a_kind_that_is_never_nsfw_has_no_column_or_filter(client: Client) -> None:
    make_note("Ghi chú thường")
    unlock(client)
    changelist = _html(client, "/admin/knowledge/note/")
    assert COLUMN not in changelist
    assert "nsfw__exact" not in changelist
    assert BOX not in _html(client, "/admin/knowledge/note/add/")


@pytest.mark.django_db
def test_the_box_shows_on_an_entry_that_has_the_mark(client: Client) -> None:
    note = make_note("Ghi chú CANARY-PRIVATE")
    force_nsfw(note)
    unlock(client)
    assert BOX in _html(client, f"/admin/knowledge/note/{note.pk}/change/")


@pytest.mark.django_db
def test_a_forged_nsfw_changes_nothing_without_the_pin(client: Client) -> None:
    person = make_person("Người thường")
    url = f"/admin/people/person/{person.pk}/change/"
    data = {"role": PersonRole.CREATOR, "note": "Đổi ghi chú", "nsfw": "on"}
    response = client.post(url, {**change_token(client, url), **data})
    assert response.status_code == 302
    person.refresh_from_db()
    assert person.nsfw is False
    response = client.post("/admin/people/person/add/", {**data, "name": "Người thêm mới"})
    assert response.status_code == 302
    assert not Entry.objects.filter(nsfw=True).exists()
    assert Entry.objects.count() == 2


# --- a page made in one mode and saved in the other -----------------------------------

MODE_INPUT = re.compile(r'<input type="hidden" name="pv_mode" value="(\w*)">')
CLOSED = "Phần NSFW đã đóng trước khi lưu, nên chưa lưu gì. Nhập PIN rồi làm lại."
WORK_FORM = {"review": "", "release_status": "", "status": ""}
# What each page of `page` sends besides the name, and a text field that is on every form.
FORMS: dict[str, tuple[dict[str, Any], str]] = {
    "/admin/fiction/fiction/": (
        {"format": FictionFormat.TEXT, "progress": "", **WORK_FORM},
        "review",
    ),
    "/admin/film/film/": (
        {"format": FilmFormat.MOVIE, "style": FilmStyle.LIVE_ACTION, **WORK_FORM},
        "review",
    ),
    "/admin/people/person/": ({"role": PersonRole.CREATOR, "note": ""}, "note"),
    "/admin/people/account/": ({"handle": "kenh_moi", "note": "", "holder": ""}, "note"),
    "/admin/collection/collection/": ({"name": "Bộ thường"}, "description"),
}
ITEMS_INPUT = re.compile(r'<input type="hidden" name="(items-[A-Z_]+)" value="(\w*)"')


def _opened(client: Client, url: str) -> dict[str, str]:
    """What an opened page sends back unseen: the mode it was made in, the stale token, and
    the counts of a collection's table of items."""
    token = {} if url.endswith("/add/") else change_token(client, url)
    html = _html(client, url)
    [made_in] = MODE_INPUT.findall(html)
    return {"pv_mode": made_in, **token, **dict(ITEMS_INPUT.findall(html))}


def _filled(page: Page, **more: Any) -> dict[str, Any]:
    form, text = FORMS[page.path]
    platform = {"platform": tiktok().pk} if page.path.endswith("/account/") else {}
    return {**form, **platform, text: "Chữ vừa gõ", **more}


def _text(entry: Entry) -> str:
    row = apps.get_model(entry._meta.label).objects.get(pk=entry.pk)
    return str(getattr(row, FORMS[f"/admin/{entry.kind.replace('.', '/')}/"][1]))


def _close(client: Client) -> None:
    assert client.post("/privacy/lock/").status_code == 302


@pytest.mark.django_db
def test_an_add_page_made_with_the_pin_saves_nothing_without_it(client: Client, page: Page) -> None:
    unlock(client)
    url = f"{page.path}add/"
    form = {**_opened(client, url), **_filled(page, name="Mục CANARY-PRIVATE mới", nsfw="on")}
    _close(client)
    before = Entry.objects.count()
    response = client.post(url, form)
    assert (response.status_code, response["Location"]) == (
        302,
        f"/privacy/unlock/?{urlencode({'next': url})}",
    )
    assert Entry.objects.count() == before
    assert CLOSED in client.get(response["Location"]).content.decode()

    unlock(client)
    assert client.post(url, form).status_code == 302
    assert Entry.objects.order_by("created_at").last().nsfw is True  # type: ignore[union-attr]


@pytest.mark.django_db
def test_a_change_page_made_with_the_pin_saves_nothing_without_it(
    client: Client, page: Page
) -> None:
    unlock(client)
    for entry in (page.normal, page.hidden):
        url = f"{page.path}{entry.pk}/change/"
        form = {**_opened(client, url), **_filled(page, nsfw="on")}
        _close(client)
        response = client.post(url, form)
        assert response["Location"] == f"/privacy/unlock/?{urlencode({'next': url})}"
        assert CLOSED in client.get(response["Location"]).content.decode()
        assert _text(entry) == ""
        unlock(client)
    page.normal.refresh_from_db()
    assert page.normal.nsfw is False

    url = f"{page.path}{page.normal.pk}/change/"
    assert client.post(url, {**_opened(client, url), **_filled(page, nsfw="on")}).status_code == 302
    page.normal.refresh_from_db()
    assert (page.normal.nsfw, _text(page.normal)) == (True, "Chữ vừa gõ")


@pytest.mark.django_db
def test_a_page_made_without_the_pin_is_saved_without_it(client: Client, page: Page) -> None:
    add, change = f"{page.path}add/", f"{page.path}{page.normal.pk}/change/"
    new = {**_opened(client, add), **_filled(page, name="Mục thường mới", nsfw="on")}
    edit = {**_opened(client, change), **_filled(page, nsfw="on")}
    unlock(client)
    assert client.post(add, new).status_code == 302
    assert client.post(change, edit).status_code == 302
    assert _text(page.normal) == "Chữ vừa gõ"
    # A forged mark is ignored, as when the mode never changed.
    assert list(Entry.objects.filter(nsfw=True).values_list("pk", flat=True)) == [page.hidden.pk]
    assert "Đóng NSFW" in _html(client, page.path)  # the session itself stays open


@pytest.mark.parametrize("made_in", ["", "OTHER"])
@pytest.mark.django_db
def test_an_unknown_page_mode_is_handled_without_the_pin(client: Client, made_in: str) -> None:
    unlock(client)
    form = {"role": PersonRole.CREATOR, "name": "Người mới", "nsfw": "on", "pv_mode": made_in}
    assert client.post("/admin/people/person/add/", form).status_code == 302
    assert not Entry.objects.filter(nsfw=True).exists()


@pytest.mark.django_db
def test_a_hidden_holder_stays_when_the_pin_comes_after_the_page(client: Client) -> None:
    holder = make_person("Người CANARY-PRIVATE", nsfw=True)
    account = make_account("Kênh thường", person=holder)
    url = f"/admin/people/account/{account.pk}/change/"
    form = {"platform": account.platform_id, "handle": "thu_nghiem", "holder": ""}
    made_public = {**_opened(client, url), **form, "note": "Ghi chú mới"}
    unlock(client)
    assert client.post(url, made_public).status_code == 302
    account.refresh_from_db()
    assert (account.holder_id, account.note) == (holder.pk, "Ghi chú mới")
    # Nor can such a page pick one: the choice is refused as it is without the PIN.
    other = make_person("Người khác CANARY-PRIVATE", nsfw=True)
    _close(client)
    picked = {**_opened(client, url), **form, "holder": other.pk}
    unlock(client)
    refused = client.post(url, picked)
    assert refused.status_code == 200
    assert "CANARY-PRIVATE" not in refused.content.decode()
    # With the PIN on both sides an empty box does clear the link.
    assert client.post(url, {**_opened(client, url), **form}).status_code == 302
    account.refresh_from_db()
    assert account.holder_id is None


@pytest.mark.django_db
def test_a_hidden_source_stays_when_the_pin_comes_after_the_page(client: Client) -> None:
    source = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    movie = make_film("Phim thường")
    update_film(movie.pk, mode=PrivacyMode.PRIVATE, now=T0, changes={"adapted_from": source.pk})
    url = f"/admin/film/film/{movie.pk}/change/"
    form = {"format": movie.format, "style": movie.style, **WORK_FORM, "adapted_from": ""}
    made_public = {**_opened(client, url), **form, "review": "Hay"}
    unlock(client)
    assert client.post(url, made_public).status_code == 302
    movie.refresh_from_db()
    assert (movie.adapted_from_id, movie.review) == (source.pk, "Hay")
    assert client.post(url, {**_opened(client, url), **form}).status_code == 302
    movie.refresh_from_db()
    assert movie.adapted_from_id is None


@pytest.mark.django_db
def test_the_picture_page_follows_the_same_rule(client: Client) -> None:
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    url = "/admin/media/media/add/"
    made_public = _opened(client, url)
    unlock(client)
    refused = client.post(url, {**made_public, "entry": hidden.pk})
    assert "entry" in refused.context["form"].errors  # no such choice on that page
    made_private = _opened(client, url)
    assert made_private == {"pv_mode": "PRIVATE"}
    _close(client)
    response = client.post(url, {**made_private, "entry": hidden.pk})
    assert response["Location"] == f"/privacy/unlock/?{urlencode({'next': url})}"


# --- hand-typed filters ----------------------------------------------------------------

NOTHING_DONE = "Bộ lọc này không dùng được nữa nên chưa làm gì. Chọn lại rồi làm lại."


@pytest.mark.parametrize(
    "query",
    [
        "/admin/people/account/?holder__isnull=0",
        "/admin/people/account/?person__isnull=0",
        "/admin/film/film/?adapted_from__isnull=0",
        "/admin/people/credit/?position=2",
        "/admin/people/person/?nsfw__exact=1",
        "/admin/people/person/?role__exact=creator&nsfw__exact=1",
        "/admin/feed/source/?nowhere=1",
        "/admin/vault/tag/?normalized__startswith=c",
    ],
)
@pytest.mark.django_db
def test_a_filter_the_page_does_not_offer_leads_to_the_list_without_filters(
    client: Client, query: str
) -> None:
    def answers() -> list[tuple[int, str]]:
        form = {"action": "delete_selected", "_selected_action": [str(new_id())], "post": "yes"}
        found = [client.get(query), client.post(query, form)]
        return [(response.status_code, response["Location"]) for response in found]

    path = query.partition("?")[0]
    empty = answers()
    assert empty == [(302, path)] * 2
    assert _html(client, path).count(NOTHING_DONE) == 1  # said for the POST, not for the GET
    hidden = make_person("Người CANARY-PRIVATE", nsfw=True)
    make_account("Kênh thường", person=hidden)
    assert answers() == empty
    assert _html(client, path).count(NOTHING_DONE) == 1


@pytest.mark.django_db
def test_reloading_the_nsfw_filter_after_the_pin_ended_shows_the_normal_list(
    client: Client,
) -> None:
    normal = make_person("Người thường")
    make_person("Người CANARY-PRIVATE", nsfw=True)
    unlock(client)
    url = "/admin/people/person/?nsfw__exact=1"
    assert "CANARY-PRIVATE" in client.get(url).content.decode()
    _close(client)
    page = client.get(url, follow=True)
    assert page.redirect_chain == [("/admin/people/person/", 302)]
    assert str(normal.pk) in page.content.decode()
    assert "CANARY-PRIVATE" not in page.content.decode()
    assert NOTHING_DONE not in page.content.decode()


@pytest.mark.django_db
def test_a_bulk_delete_confirmed_after_the_pin_ended_says_nothing_was_done(
    client: Client,
) -> None:
    hidden = make_person("Người CANARY-PRIVATE", nsfw=True)
    form = {"action": "delete_selected", "_selected_action": [str(hidden.pk)], "post": "yes"}
    unlock(client)
    url = "/admin/people/person/?nsfw__exact=1"
    assert client.post(url, {**form, "post": ""}).status_code == 200  # asks to confirm
    _close(client)
    page = client.post(url, form, follow=True).content.decode()
    assert page.count(NOTHING_DONE) == 1
    assert "CANARY-PRIVATE" not in page
    assert Entry.objects.get(pk=hidden.pk).deleted_at is None


@pytest.mark.parametrize(
    "query",
    [
        "/admin/people/credit/?role__exact=actor",
        "/admin/people/person/?relationship=friend&lost_contact__exact=1",
        "/admin/film/film/?adapted=none&style__exact=animation",
        "/admin/finance/ledgerentry/?occurred_on__year=2026&flow__exact=expense",
        "/admin/finance/wallet/?currency__id__exact=1",
        "/admin/media/media/?is_primary__exact=1",
        "/admin/vault/tag/?group__id__exact=1",
        "/admin/vault/country/?common__exact=1",
    ],
)
@pytest.mark.django_db
def test_the_filters_a_page_offers_still_work(client: Client, query: str) -> None:
    assert client.get(query).status_code in (200, 302)  # 302: an unknown id, "?e=1"


# --- tags and groups ----------------------------------------------------------------


@dataclass(frozen=True)
class HiddenTags:
    group: TagGroup  # every tag of it sits only on an NSFW entry
    tag: Tag
    in_shown_group: Tag
    shared: Tag  # on a normal entry and on an NSFW one


@pytest.fixture
def tags() -> HiddenTags:
    private = PrivacyMode.PRIVATE
    hidden_entry = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    normal = make_fiction("Truyện thường")
    group = services.create_group(mode=private, name="Nhóm CANARY-PRIVATE")
    tag = services.create_tag(group.pk, mode=private, name=NSFW_HIDDEN)
    shown_group = TagGroup.objects.get(name="Bối cảnh")
    in_shown_group = services.create_tag(shown_group.pk, mode=private, name=NSFW_HIDDEN)
    shared = Tag.objects.get(group=shown_group, name="Hiện Đại")
    for one in (tag, in_shown_group, shared):
        services.tag_entry(hidden_entry.pk, one.pk, mode=private, now=T0)
    services.tag_entry(normal.pk, shared.pk, mode=private, now=T0)
    return HiddenTags(group, tag, in_shown_group, shared)


@pytest.mark.django_db
def test_tag_pages_leave_out_what_sits_only_on_nsfw_entries(
    client: Client, tags: HiddenTags
) -> None:
    hidden_ids = {str(tags.group.pk), str(tags.tag.pk), str(tags.in_shown_group.pk)}
    link = EntryTag.objects.get(tag=tags.shared, entry__nsfw=True)
    hidden_ids |= {str(link.pk), str(link.entry_id)}
    pages = [
        "/admin/vault/taggroup/", "/admin/vault/tag/", "/admin/vault/tag/add/",
        f"/admin/vault/tag/{tags.shared.pk}/change/",
        f"/admin/vault/tag/{tags.shared.pk}/delete/",
    ]  # fmt: skip
    for path in pages:
        html = _html(client, path)
        assert "CANARY-PRIVATE" not in html, path
        assert not [one for one in hidden_ids if one in html], path
    for path in (
        f"/admin/vault/taggroup/{tags.group.pk}/change/",
        f"/admin/vault/taggroup/{tags.group.pk}/delete/",
        f"/admin/vault/tag/{tags.tag.pk}/change/",
        f"/admin/vault/tag/{tags.tag.pk}/delete/",
        f"/admin/vault/tag/{tags.in_shown_group.pk}/change/",
    ):
        response = client.get(path)
        assert (response.status_code, response["Location"]) == (302, "/admin/"), path

    unlock(client)
    assert "CANARY-PRIVATE" in _html(client, "/admin/vault/tag/")
    assert "CANARY-PRIVATE" in _html(client, "/admin/vault/taggroup/")
    assert "CANARY-PRIVATE" in _html(client, "/admin/vault/tag/add/")


@pytest.mark.django_db
def test_tags_and_groups_are_managed_without_the_pin(client: Client) -> None:
    add_group = {"name": "Nhóm thử", "position": "9"}
    assert client.post("/admin/vault/taggroup/add/", add_group).status_code == 302
    group = TagGroup.objects.get(name="Nhóm thử")
    add_tag = {"group": group.pk, "name": "Tag thử"}
    assert client.post("/admin/vault/tag/add/", add_tag).status_code == 302
    tag = Tag.objects.get(group=group)
    kept = client.post(f"/admin/vault/taggroup/{group.pk}/delete/", {"post": "yes"}, follow=True)
    assert services.GroupNotEmpty.public_message in kept.content.decode()
    tag_delete = f"/admin/vault/tag/{tag.pk}/delete/"
    assert (
        client.post(tag_delete, {**delete_token(client, tag_delete), "post": "yes"}).status_code
        == 302
    )
    group_delete = f"/admin/vault/taggroup/{group.pk}/delete/"
    client.post(group_delete, {**delete_token(client, group_delete), "post": "yes"})
    assert not TagGroup.objects.filter(pk=group.pk).exists()


@pytest.mark.django_db
def test_refusing_a_bulk_delete_of_a_group_names_no_hidden_tag(
    client: Client, tags: HiddenTags
) -> None:
    group = tags.in_shown_group.group
    response = client.post(
        "/admin/vault/taggroup/",
        {"action": "delete_selected", "_selected_action": [group.pk]},
    )
    html = response.content.decode()
    assert services.GroupNotEmpty.public_message in html
    assert str(tags.in_shown_group.pk) not in html


@pytest.mark.django_db
def test_every_entry_box_labels_nsfw_with_pin_and_hides_it_without_pin(client: Client) -> None:
    story = make_fiction("Trùng tên")
    story_nsfw = make_fiction("Trùng tên CANARY-PRIVATE", nsfw=True)
    film = make_film("Phim trùng tên")
    film_nsfw = make_film("Phim trùng tên CANARY-PRIVATE", nsfw=True)
    person = make_person("Người trùng tên")
    person_nsfw = make_person("Người trùng tên CANARY-PRIVATE", nsfw=True)
    shelf_nsfw = make_collection("Bộ CANARY-PRIVATE", nsfw=True)

    def field_choices(url: str, field_name: str, *, formset: bool = False) -> dict[str, str]:
        resp = client.get(url)
        assert resp.status_code == 200
        if formset:
            field = resp.context["inline_admin_formsets"][0].formset.forms[-1].fields[field_name]
        elif "adminform" in resp.context:
            field = resp.context["adminform"].form.fields[field_name]
        else:
            field = resp.context["form"].fields[field_name]
        return {str(key): str(label) for key, label in field.choices if key}

    boxes = [
        # (url, field_name, formset, normal_id, normal_label, nsfw_id, nsfw_label)
        (
            "/admin/film/film/add/",
            "adapted_from",
            False,
            story.pk,
            "Trùng tên",
            story_nsfw.pk,
            "Trùng tên CANARY-PRIVATE (NSFW)",
        ),
        (
            "/admin/people/account/add/",
            "holder",
            False,
            person.pk,
            "Người trùng tên",
            person_nsfw.pk,
            "Người trùng tên CANARY-PRIVATE (NSFW)",
        ),
        (
            "/admin/people/credit/add/",
            "person",
            False,
            person.pk,
            "Người trùng tên",
            person_nsfw.pk,
            "Người trùng tên CANARY-PRIVATE (NSFW)",
        ),
        (
            "/admin/people/credit/add/",
            "work",
            False,
            story.pk,
            "Trùng tên (Truyện)",
            story_nsfw.pk,
            "Trùng tên CANARY-PRIVATE (Truyện, NSFW)",
        ),
        (
            "/admin/people/credit/add/",
            "work",
            False,
            film.pk,
            "Phim trùng tên (Phim)",
            film_nsfw.pk,
            "Phim trùng tên CANARY-PRIVATE (Phim, NSFW)",
        ),
        (
            "/admin/media/media/add/",
            "entry",
            False,
            story.pk,
            "Trùng tên (Truyện)",
            story_nsfw.pk,
            "Trùng tên CANARY-PRIVATE (Truyện, NSFW)",
        ),
        (
            "/admin/collection/collection/add/",
            "entry",
            True,
            story.pk,
            "Trùng tên (Truyện)",
            story_nsfw.pk,
            "Trùng tên CANARY-PRIVATE (Truyện, NSFW)",
        ),
    ]

    # Without the PIN: no NSFW entry appears in any box.
    for url, field_name, formset, normal_id, normal_label, nsfw_id, _ in boxes:
        offered = field_choices(url, field_name, formset=formset)
        assert offered.get(str(normal_id)) == normal_label, (url, field_name)
        assert str(nsfw_id) not in offered, (url, field_name)
        assert all("CANARY-PRIVATE" not in label for label in offered.values()), (url, field_name)

    # With the PIN: every box shows the NSFW label; normal entries stay plain.
    unlock(client)
    for url, field_name, formset, normal_id, normal_label, nsfw_id, nsfw_label in boxes:
        offered = field_choices(url, field_name, formset=formset)
        assert offered.get(str(normal_id)) == normal_label, (url, field_name)
        assert offered.get(str(nsfw_id)) == nsfw_label, (url, field_name)
    # Existing NSFW collection change page also keeps the NSFW label from EntryKindChoiceField.
    shelf_choices = field_choices(
        f"/admin/collection/collection/{shelf_nsfw.pk}/change/", "entry", formset=True
    )
    assert shelf_choices.get(str(story_nsfw.pk)) == "Trùng tên CANARY-PRIVATE (Truyện, NSFW)"


@pytest.mark.parametrize("kind", ["arc", "chapter", "episode"])
@pytest.mark.django_db
def test_without_pin_posting_to_hidden_work_part_answers_like_missing(
    client: Client, kind: str
) -> None:
    private = PrivacyMode.PRIVATE
    read_state: Callable[[], tuple[Any, ...]]
    if kind == "arc":
        story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
        arc = services.add_arc(
            story.pk,
            mode=private,
            name="Giai đoạn CANARY-PRIVATE",
            summary="Tóm tắt CANARY-PRIVATE",
        )
        row_id = arc.pk
        base = "/admin/vault/workarc/"
        change_fields: dict[str, Any] = {
            "name": "Tên thử đổi",
            "first_text": "",
            "last_text": "",
            "summary": "Tóm tắt thử đổi",
        }

        def read_arc() -> tuple[Any, ...]:
            current = WorkArc.objects.get(pk=row_id)
            return (current.name, current.summary, current.rev)

        read_state = read_arc
    elif kind == "chapter":
        story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
        chapter = add_chapter(
            story.pk,
            mode=private,
            number=Decimal("1"),
            title="Chương CANARY-PRIVATE",
            note="Ghi chú CANARY-PRIVATE",
            summary="Tóm tắt CANARY-PRIVATE",
        )
        row_id = chapter.pk
        base = "/admin/fiction/chapter/"
        change_fields = {
            "volume": "",
            "kind": ChapterKind.CHAPTER,
            "number": "1",
            "title": "Tên thử đổi",
            "marked": "on",
            "note": "Ghi chú thử đổi",
            "summary": "Tóm tắt thử đổi",
        }

        def read_chapter() -> tuple[Any, ...]:
            current = Chapter.objects.get(pk=row_id)
            return (current.title, current.note, current.summary, current.rev)

        read_state = read_chapter
    else:
        movie = make_film("Phim CANARY-PRIVATE", nsfw=True)
        [created] = add_episodes(movie.pk, mode=private, season=1, first=1, last=1)
        episode = update_episode(
            created.pk,
            mode=private,
            changes={
                "title": "Tập CANARY-PRIVATE",
                "note": "Ghi chú CANARY-PRIVATE",
                "summary": "Tóm tắt CANARY-PRIVATE",
            },
        )
        row_id = episode.pk
        base = "/admin/film/episode/"
        change_fields = {
            "season": "1",
            "number": "1",
            "title": "Tên thử đổi",
            "marked": "on",
            "note": "Ghi chú thử đổi",
            "summary": "Tóm tắt thử đổi",
        }

        def read_episode() -> tuple[Any, ...]:
            current = Episode.objects.get(pk=row_id)
            return (current.title, current.note, current.summary, current.rev)

        read_state = read_episode

    before_state = read_state()
    change_payload = {**_opened(client, f"{base}add/"), **change_fields}
    missing = new_id()

    for suffix, payload in (("change", change_payload), ("delete", {"post": "yes"})):
        before_outbox = SyncChange.objects.count()
        expected = client.post(f"{base}{missing}/{suffix}/", payload)
        expected_loc = expected.headers.get("Location", "")
        if expected_loc:
            client.get(expected_loc)  # consume messages before comparing the hidden id

        actual = client.post(f"{base}{row_id}/{suffix}/", payload)
        actual_loc = actual.headers.get("Location", "")
        actual_after = (
            client.get(actual_loc).content.decode() if actual_loc else actual.content.decode()
        )

        assert actual.status_code == expected.status_code, (kind, suffix)
        assert actual_loc.replace(str(row_id), str(missing)) == expected_loc, (kind, suffix)
        assert "CANARY-PRIVATE" not in actual.content.decode(), (kind, suffix)
        assert "CANARY-PRIVATE" not in actual_after, (kind, suffix)
        assert SyncChange.objects.count() == before_outbox, (kind, suffix)
        assert read_state() == before_state, (kind, suffix)
