"""Links between notes: the rows worked out of the text, which note a link finds, and what a
new title does to them (docs/modules/small-gaps.md → 2. Notes → Links)."""

from collections.abc import Callable
from datetime import datetime, timedelta
from unicodedata import normalize
from uuid import UUID

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.fiction.tests.factories import make_fiction
from apps.knowledge import selectors, services
from apps.knowledge.models import Note, NoteLink
from apps.knowledge.tests.factories import T0, make_note
from apps.portability.parse import FileKind, Upload, UploadFile
from apps.portability.selectors import preview_import
from apps.portability.services import run_import
from apps.vault import services as vault
from apps.vault.models import NAME_MAX_LENGTH, NameLanguage, SyncChange, Tag
from apps.vault.tests.factories import force_nsfw
from shared.privacy import PrivacyMode
from tests.helpers import change_token, make_owner_client

PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE
BEANS = "Chọn hạt cà phê"
BREW = "Pha cà phê phin"
JSON = "application/json"
pytestmark = pytest.mark.django_db


def day(number: int) -> datetime:
    return T0 + timedelta(days=number)


def targets(note: Note) -> list[str]:
    return list(
        NoteLink.objects.filter(note=note).order_by("order").values_list("target", flat=True)
    )


def edit(note: Note, body: str, *, at: datetime = T0) -> None:
    services.update_note(note.pk, mode=PUBLIC, now=at, changes={"body": body})


def rename(note: Note, text: str, *, at: datetime = T0) -> None:
    vault.rename_entry(note.pk, mode=PUBLIC, now=at, text=text)


def names(note: Note) -> tuple[str, list[str]]:
    """The title, and the other names."""
    rows = list(note.names.order_by("id").values_list("text", "is_primary"))
    [title] = [text for text, is_primary in rows if is_primary]
    return title, [text for text, is_primary in rows if not is_primary]


def leads_to(target: str) -> UUID:
    return selectors.find_linked([target], mode=PUBLIC)[target].id


def outgoing(note: Note) -> list[UUID]:
    return [found.id for found in selectors.outgoing(note, mode=PUBLIC)]


def backlinks(note: Note) -> list[UUID]:
    return [found.id for found in selectors.backlinks(note, mode=PUBLIC)]


# --- the rows ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (f"Xem [[{BEANS}]]", ["chọn hạt cà phê"]),
        ("[[Hạt|hạt ngon]] rồi [[Phin#Rửa phin]]", ["hạt", "phin"]),
        ("![[Hạt]]", ["hạt"]),
        ("[[Phin#^khoi]]", ["phin"]),
        ("[[Hạt]] [[hạt]]", ["hạt", "hạt"]),
        ("| A |\n| - |\n| [[Hạt\\|h]] |", ["hạt"]),
        ("==[[Hạt]]==\n\n- [ ] [[Phin]]\n\nxem[^1]\n\n[^1]: [[Nước]]", ["hạt", "phin", "nước"]),
        ("> [!note] [[Hạt]]\n> [[Phin]]", ["hạt", "phin"]),
        ("`[[Hạt]]`\n\n```\n[[Hạt]]\n```", []),
        ("%% [[Hạt]] %%", []),
        ("---\nup: '[[Hạt]]'\n---\nchữ", []),
        ("[hạt](Hạt.md) [web](https://example.com) ![ảnh](a.jpg)", []),
        ("[[#Mục nhỏ]] [[???]]", []),
        (f"[[{'a' * NAME_MAX_LENGTH}]] [[{'b' * (NAME_MAX_LENGTH + 1)}]]", ["a" * NAME_MAX_LENGTH]),
        ("", []),
    ],
)
def test_a_note_keeps_a_row_for_each_wikilink_to_a_name(body: str, expected: list[str]) -> None:
    assert targets(make_note(body=body)) == expected


def test_the_rows_follow_an_edit_and_go_with_a_purge() -> None:
    note = make_note(body="[[Hạt]] [[Phin]]")
    edit(note, "[[Phin]] [[Nước]] [[Hạt]]")
    assert targets(note) == ["phin", "nước", "hạt"]
    edit(note, "chữ")
    assert targets(note) == []
    edit(note, "[[Hạt]]")
    vault.trash_entry(note.pk, mode=PUBLIC, now=T0)
    assert targets(note) == ["hạt"]
    vault.purge_entry(note.pk, mode=PUBLIC)
    assert not NoteLink.objects.exists()


def test_an_imported_note_has_its_links() -> None:
    data = f"Tiêu đề,Nội dung\n{BREW},Xem [[{BEANS}]]\n".encode()
    upload = Upload(FileKind.CSV, (UploadFile("notes.csv", data),))
    preview = preview_import("notes", mode=PUBLIC, upload=upload)
    run_import(
        "notes",
        mode=PUBLIC,
        now=T0,
        upload=upload,
        chosen={2},
        fingerprint=preview.fingerprint,
    )
    assert targets(Note.objects.get()) == ["chọn hạt cà phê"]


def test_a_rebuild_gives_the_notes_from_before_their_rows() -> None:
    note = make_note(body="[[Hạt]]")
    NoteLink.objects.all().delete()
    vault.rebuild_search_index()
    assert targets(note) == ["hạt"]


def test_nothing_is_written_again_when_the_links_are_the_same() -> None:
    note = make_note(body="[[Hạt]] [[Phin]]")
    rows = set(NoteLink.objects.values_list("pk", flat=True))
    with CaptureQueriesContext(connection) as queries:
        edit(note, "Dùng [[Hạt]] và [[Phin]]")
        vault.set_favorite(note.pk, mode=PUBLIC, now=T0, favorite=True)
        vault.rebuild_search_index()
    writes = [
        query["sql"]
        for query in queries.captured_queries
        if "knowledge_notelink" in query["sql"] and not query["sql"].startswith("SELECT")
    ]
    assert writes == []
    assert set(NoteLink.objects.values_list("pk", flat=True)) == rows


def test_the_rows_are_no_change_to_send() -> None:
    note = make_note()
    before = SyncChange.objects.count()
    edit(note, "[[Hạt]] [[Phin]]")
    assert SyncChange.objects.count() == before + 1  # the note itself


# --- which note a link finds ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("typed", "is_found"),
    [
        ("CHỌN hạt, cà-phê!", True),
        (normalize("NFD", BEANS), True),
        ("Chon hat ca phe", False),
        ("Chọn hạt", False),
    ],
)
def test_a_link_is_matched_as_names_are_compared(typed: str, is_found: bool) -> None:
    beans = make_note(BEANS)
    source = make_note(BREW, body=f"[[{typed}]]")
    assert outgoing(source) == ([beans.pk] if is_found else [])
    assert backlinks(beans) == ([source.pk] if is_found else [])


def test_a_title_comes_before_another_name_however_new() -> None:
    title = make_note("Hạt")
    other = make_note("Phin")
    vault.add_name(
        other.pk, mode=PUBLIC, text="Hạt", language=NameLanguage.VI, primary=False, now=day(5)
    )
    found = selectors.find_linked(["hạt", "phin"], mode=PUBLIC)
    assert (found["hạt"].id, found["hạt"].title, found["hạt"].several) == (title.pk, "Hạt", ())
    vault.trash_entry(title.pk, mode=PUBLIC, now=day(6))
    found = selectors.find_linked(["hạt"], mode=PUBLIC)
    assert (found["hạt"].id, found["hạt"].title) == (other.pk, "Phin")
    vault.restore_entry(title.pk, mode=PUBLIC, now=day(7))
    assert leads_to("hạt") == title.pk


def test_of_several_notes_the_most_recently_updated_is_found_then_the_highest_id() -> None:
    first, second, third = (make_note("Hạt") for _ in range(3))
    highest = max(first.pk, second.pk, third.pk)
    assert leads_to("hạt") == highest
    edit(first, "mới", at=day(1))
    found = selectors.find_linked(["hạt"], mode=PUBLIC)["hạt"]
    assert found.id == first.pk
    assert set(found.several) == {first.pk, second.pk, third.pk}


def test_each_linked_note_stands_once_in_the_order_of_the_text() -> None:
    beans, phin = make_note("Hạt"), make_note("Phin")
    vault.add_name(
        beans.pk, mode=PUBLIC, text="Bean", language=NameLanguage.EN, primary=False, now=T0
    )
    source = make_note(BREW, body="[[Không có]] [[Phin]] [[Bean]] [[Hạt]] [[phin]]")
    assert outgoing(source) == [phin.pk, beans.pk]


def test_a_backlink_is_a_live_other_note_whose_link_leads_here_now() -> None:
    old, new = make_note("Hạt", at=day(0)), make_note("Hạt", at=day(1))
    zed = make_note("Z", body="[[Hạt]] [[hạt]]")
    ash = make_note("Ă", body="[[Hạt]]")
    trashed = make_note("Đã xóa", body="[[Hạt]]")
    vault.trash_entry(trashed.pk, mode=PUBLIC, now=T0)
    edit(new, "[[Hạt]]", at=day(2))  # to itself

    assert backlinks(new) == [ash.pk, zed.pk]  # by title, Vietnamese order
    assert backlinks(old) == []  # the same words, but they lead to the newer one
    edit(old, "chữ", at=day(3))
    assert backlinks(new) == []
    assert backlinks(old) == [ash.pk, new.pk, zed.pk]


def test_a_story_or_a_hidden_note_with_that_title_is_never_found() -> None:
    make_fiction(BEANS)
    hidden = make_note(BEANS, body="CANARY-PRIVATE [[Phin]]")
    force_nsfw(hidden)
    phin = make_note("Phin", body=f"[[{BEANS}]]")
    assert outgoing(phin) == []
    assert backlinks(phin) == []
    assert selectors.linking_count("phin", mode=PUBLIC) == 0


def test_the_queries_do_not_grow_with_the_targets(django_assert_num_queries: Callable) -> None:  # type: ignore[type-arg]
    made = [make_note(f"Ghi chú {number}") for number in range(30)]
    with django_assert_num_queries(1):
        one = selectors.find_linked(["ghi chú 1"], mode=PUBLIC)
    with django_assert_num_queries(1):
        found = selectors.find_linked([f"ghi chú {n}" for n in range(300)], mode=PUBLIC)
    assert len(one) == 1
    assert {note.id for note in found.values()} == {note.pk for note in made}


def test_a_shared_title_is_told_only_when_something_links_to_it() -> None:
    first, second = make_note("Hạt"), make_note("hạt!")
    alone = make_note("Phin")
    assert selectors.shared_titles(first, mode=PUBLIC) == []
    make_note(BREW, body="[[Hạt]] [[Phin]]")
    assert [(s.name, s.count) for s in selectors.shared_titles(first, mode=PUBLIC)] == [("Hạt", 2)]
    assert [(s.name, s.count) for s in selectors.shared_titles(second, mode=PUBLIC)] == [
        ("hạt!", 2)
    ]
    assert selectors.shared_titles(alone, mode=PUBLIC) == []


def test_another_name_equal_to_a_title_shares_nothing() -> None:
    title, other = make_note("Hạt"), make_note("Phin")
    vault.add_name(
        other.pk, mode=PUBLIC, text="Hạt", language=NameLanguage.VI, primary=False, now=T0
    )
    make_note(BREW, body="[[Hạt]]")
    assert selectors.shared_titles(title, mode=PUBLIC) == []
    assert selectors.shared_titles(other, mode=PUBLIC) == []


# --- renaming ------------------------------------------------------------------------------


def test_a_linked_title_stays_as_another_name_and_the_link_still_leads_there() -> None:
    beans = make_note(BEANS)
    source = make_note(BREW, body=f"[[{BEANS}]]")
    before = SyncChange.objects.count()
    rename(beans, "Chọn hạt")
    assert names(beans) == ("Chọn hạt", [BEANS])
    assert outgoing(source) == [beans.pk]
    assert backlinks(beans) == [source.pk]
    assert SyncChange.objects.count() == before + 1
    assert Note.objects.get(pk=source.pk).body == f"[[{BEANS}]]"


@pytest.mark.parametrize("linked_by", ["nobody", "a trashed note", "another title"])
def test_a_title_no_live_note_links_to_is_replaced(linked_by: str) -> None:
    beans = make_note(BEANS)
    if linked_by == "a trashed note":
        source = make_note(BREW, body=f"[[{BEANS}]]")
        vault.trash_entry(source.pk, mode=PUBLIC, now=T0)
    elif linked_by == "another title":
        make_note(BREW, body="[[Hạt]]")
    rename(beans, "Chọn hạt")
    assert names(beans) == ("Chọn hạt", [])


def test_only_another_way_to_write_the_title_keeps_one_name() -> None:
    beans = make_note(BEANS)
    make_note(BREW, body=f"[[{BEANS}]]")
    rename(beans, BEANS.upper())
    assert names(beans) == (BEANS.upper(), [])


def test_going_back_to_the_old_title_leaves_no_double_name() -> None:
    beans = make_note(BEANS)
    source = make_note(BREW, body=f"[[{BEANS}]]")
    rename(beans, "Chọn hạt")
    rename(beans, BEANS)
    assert names(beans) == (BEANS, [])
    assert outgoing(source) == [beans.pk]


def test_a_new_note_with_the_old_title_takes_the_links_over() -> None:
    beans = make_note(BEANS)
    source = make_note(BREW, body=f"[[{BEANS}]]")
    rename(beans, "Chọn hạt", at=day(1))
    taker = make_note(BEANS)
    assert outgoing(source) == [taker.pk]
    assert (backlinks(taker), backlinks(beans)) == ([source.pk], [])


def test_a_story_is_renamed_as_before() -> None:
    story = make_fiction(BEANS)
    make_note(BREW, body=f"[[{BEANS}]]")
    vault.rename_entry(story.pk, mode=PUBLIC, now=T0, text="Tên mới")
    assert list(story.names.values_list("text", flat=True)) == ["Tên mới"]


def test_a_new_main_name_through_the_names_api_keeps_the_link() -> None:
    owner = make_owner_client()
    beans = make_note(BEANS)
    source = make_note(BREW, body=f"[[{BEANS}]]")
    added = owner.post(
        f"/api/entries/{beans.pk}/names",
        {"text": "Chọn hạt", "language": "vi", "primary": True},
        content_type=JSON,
    )
    assert added.status_code == 201
    assert names(beans) == ("Chọn hạt", [BEANS])
    page = owner.get(f"/api/notes/{source.pk}/page").json()
    assert page["links"] == [{"id": str(beans.pk), "name": "Chọn hạt"}]


def _save_title(owner: Client, note: Note, title: str) -> list[str]:
    """Save a new title on the edit page; the messages of the next page."""
    url = f"/admin/knowledge/note/{note.pk}/change/"
    response = owner.post(
        url, {**change_token(owner, url), "name": title, "body": note.body}, follow=True
    )
    assert response.redirect_chain
    return [str(message) for message in response.context["messages"]]


def test_the_edit_page_says_that_it_kept_the_old_title() -> None:
    owner = make_owner_client()
    beans = make_note(BEANS)
    make_note(BREW, body=f"[[{BEANS}]] [[{BEANS}|hạt]]")
    make_note("Mua sắm", body=f"[[{BEANS}]]")
    kept = "Giữ tên cũ làm tên khác vì có 2 ghi chú đang liên kết tới."
    assert kept in _save_title(owner, beans, "Chọn hạt")
    assert names(beans) == ("Chọn hạt", [BEANS])
    # The title it has now is linked by nobody; writing it in capitals changes no name.
    assert not [text for text in _save_title(owner, beans, "CHỌN HẠT") if "Giữ tên cũ" in text]
    assert not [text for text in _save_title(owner, beans, "Hạt ngon") if "Giữ tên cũ" in text]
    assert names(beans) == ("Hạt ngon", [BEANS])


def test_a_link_of_a_note_to_itself_keeps_its_old_title_too() -> None:
    owner = make_owner_client()
    beans = make_note(BEANS, body=f"# Rang\n\n[[{BEANS}#Rang]]")
    kept = "Giữ tên cũ làm tên khác vì có 1 ghi chú đang liên kết tới."
    assert kept in _save_title(owner, beans, "Chọn hạt")
    assert names(beans) == ("Chọn hạt", [BEANS])
    html = owner.get(f"/api/notes/{beans.pk}/page").json()["html"]
    assert '<a href="#h-1" class="internal-link"' in html
    assert ">Chọn hạt &gt; Rang</a>" in html
    assert backlinks(beans) == []


def test_tags_and_stars_leave_the_links_alone() -> None:
    note = make_note(body="[[Hạt]]")
    tag = Tag.objects.get(name="1v1")
    vault.set_entry_tags(note.pk, [tag.pk], mode=PRIVATE, now=T0)
    assert targets(note) == ["hạt"]
