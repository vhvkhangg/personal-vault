"""Pictures in the text of a note (docs/modules/small-gaps.md → 2. Notes → Pictures in the
text)."""

import re
from html import unescape
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from markdown_it.token import Token

from apps.fiction.tests.factories import make_fiction
from apps.knowledge import services
from apps.knowledge.models import Note
from apps.knowledge.page import note_page
from apps.knowledge.pictures import insert_code
from apps.knowledge.tests.factories import T0, make_note
from apps.media import services as media
from apps.media.models import Media
from apps.media.tests.factories import configure_drive, picture_bytes, private_picture, upload
from shared.ids import new_id
from shared.markdown import picture_codes
from shared.markdown.parser import MARKDOWN
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE
GONE = '<span class="remote-image" title="Ảnh này không còn.">Phin</span>'
IN_TEXT = "Ảnh này đang nằm trong nội dung ghi chú."
MEDIA = "/admin/media/media/"
pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _drive(settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    configure_drive(settings, tmp_path / "drive", monkeypatch)


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def add_picture(entry_id: UUID, *, color: str = "red", caption: str = "") -> Media:
    [row] = media.add_media(
        entry_id, mode=PRIVATE, files=[upload(data=picture_bytes(color=color))], caption=caption
    )
    return row


def write(note: Note, body: str) -> None:
    services.update_note(note.pk, mode=PUBLIC, now=T0, changes={"body": body})


def code(picture: Media) -> str:
    return f"![Phin](anh:{str(picture.pk)[-12:]})"


def html_of(note: Note, *, mode: PrivacyMode = PUBLIC) -> str:
    return note_page(note.pk, mode=mode).html


def shown(picture: Media, caption: str = "Phin", *, api: str = "/api") -> str:
    under = f"<br>{caption}" if caption else ""
    return (
        f'<span class="note-image"><a href="{api}/media/{picture.pk}/file" target="_blank" '
        f'rel="noopener noreferrer"><img src="{api}/media/{picture.pk}/small" alt="{caption}" '
        f'loading="lazy"></a>{under}</span>'
    )


def change_url(note: Note) -> str:
    return f"/admin/knowledge/note/{note.pk}/change/"


def read_url(note: Note) -> str:
    return f"/admin/knowledge/note/read/{note.pk}"


# --- the laid-out page ---------------------------------------------------------------------


def test_a_picture_of_the_note_stands_in_its_text() -> None:
    note = make_note()
    picture = add_picture(note.pk, caption="Bàn cạnh cửa sổ")
    write(note, f"trước\n\n{code(picture)}\n\nsau")
    assert html_of(note) == f"<p>trước</p>\n<p>{shown(picture)}</p>\n<p>sau</p>"
    assert html_of(note, mode=PRIVATE).count(shown(picture, api="/api/nsfw")) == 1
    write(note, code(picture).replace("Phin", ""))
    assert html_of(note) == f"<p>{shown(picture, 'Bàn cạnh cửa sổ')}</p>"


def test_the_addresses_on_the_page_answer_the_picture(owner: Client) -> None:
    note = make_note()
    write(note, code(add_picture(note.pk)))
    for _ in range(2):  # without the PIN, then with it
        page = owner.get(read_url(note)).content.decode()
        addresses = re.findall(r'(?:src|href)="(/api/[^"]+/media/[^"]+|/api/media/[^"]+)"', page)
        assert len(addresses) == 2
        assert [owner.get(address).status_code for address in addresses] == [200, 200]
        unlock(owner)


def test_two_pictures_with_the_same_code_show_the_first_of_the_page() -> None:
    note = make_note()
    second, first = add_picture(note.pk), add_picture(note.pk, color="blue")
    twin = UUID(hex=f"{'0' * 20}{first.pk.hex[-12:]}")
    Media.objects.filter(pk=second.pk).update(id=twin, is_primary=False)
    Media.objects.filter(pk=first.pk).update(is_primary=True)
    write(note, code(first))
    assert html_of(note) == f"<p>{shown(first)}</p>"


@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
def test_a_picture_of_another_entry_is_not_there(mode: PrivacyMode) -> None:
    """A note, a story and an NSFW story: the same answer as for a code of nothing."""
    hidden = make_fiction("CANARY-PRIVATE", nsfw=True)
    [secret] = media.add_media(
        hidden.pk, mode=PRIVATE, files=[upload(data=private_picture())], caption="CANARY-PRIVATE"
    )
    others = [add_picture(entry.pk) for entry in (make_note("Khác"), make_fiction("Truyện A"))]
    note = make_note()
    answers = []
    for body in ("![Phin](anh:000000000000)", *(code(row) for row in (secret, *others))):
        write(note, body)
        answers.append(html_of(note, mode=mode))
    assert answers == [f"<p>{GONE}</p>"] * 4
    write(note, "![](anh:000000000000)")
    unknown = html_of(note, mode=mode)
    write(note, code(secret).replace("Phin", ""))
    assert html_of(note, mode=mode) == unknown


def test_a_trashed_picture_is_gone_until_it_is_restored() -> None:
    note = make_note()
    picture = add_picture(note.pk)
    write(note, code(picture))
    media.trash_media(picture.pk, mode=PUBLIC, now=T0)
    assert html_of(note) == f"<p>{GONE}</p>"
    media.restore_media(picture.pk, mode=PUBLIC)
    assert html_of(note) == f"<p>{shown(picture)}</p>"


@pytest.mark.parametrize("has_own", [True, False])
@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
def test_a_hand_written_picture_of_another_entry_is_not_loaded(
    mode: PrivacyMode, has_own: bool
) -> None:
    """Of another note and of an NSFW story: the page of an id that is nowhere, but for the id."""
    hidden = make_fiction("CANARY-PRIVATE", nsfw=True)
    [secret] = media.add_media(hidden.pk, mode=PRIVATE, files=[upload(data=private_picture())])
    foreign = add_picture(make_note("Khác").pk)
    note = make_note()
    own = ""
    if has_own:
        api = "/api" if mode is PUBLIC else "/api/nsfw"
        own = f'<img src="{api}/media/{add_picture(note.pk).pk}/small">'

    def page_of(picture_id: UUID) -> str:
        addresses = [
            f"{api}/media/{picture_id}/{size}"
            for api in ("/api", "/api/nsfw")
            for size in ("small", "file")
        ]
        raw = "".join(f'<a href="{one}">x</a><img src="{one}">' for one in addresses)
        typed = " ".join(f"![x]({one}) [x]({one})" for one in addresses)
        write(note, f"{own}{raw}\n\n{typed}")
        html = html_of(note, mode=mode)
        assert re.findall("<img[^>]*>", html) == ([own] if own else [])
        assert "href=" not in html
        return html.replace(str(picture_id), "ID")

    nowhere = page_of(new_id())
    assert [page_of(picture.pk) for picture in (foreign, secret)] == [nowhere, nowhere]


def test_the_api_answers_the_page_with_its_pictures(owner: Client) -> None:
    note = make_note()
    picture = add_picture(note.pk)
    write(note, code(picture))
    assert owner.get(f"/api/notes/{note.pk}/page").json()["html"] == f"<p>{shown(picture)}</p>"


def test_the_queries_do_not_grow_with_the_pictures(owner: Client) -> None:
    few, many = make_note("Ít"), make_note("Nhiều")
    write(few, code(add_picture(few.pk)))
    for batch in range(5):
        files = [
            upload(f"{n}.png", data=picture_bytes(size=(10 + batch, 10 + n))) for n in range(10)
        ]
        media.add_media(many.pk, mode=PUBLIC, files=files)
    write(many, "\n\n".join(code(row) for row in Media.objects.filter(entry_id=many.pk)))
    # The box opens each small picture, and `sync.require_turned_on` asks for the machine each time.
    for address, asked_each_time in ((read_url, None), (change_url, 'FROM "sync_machine"')):
        owner.get(address(few))
        counts = []
        for note in (few, many):
            with CaptureQueriesContext(connection) as queries:
                page = owner.get(address(note)).content.decode()
            counts.append(
                sum(
                    asked_each_time is None or asked_each_time not in query["sql"]
                    for query in queries.captured_queries
                )
            )
        assert page.count("<img ") == 50
        assert counts[0] == counts[1]


# --- the box "Ảnh" of the edit page --------------------------------------------------------


def test_walkthrough_a_picture_between_two_paragraphs(owner: Client) -> None:
    """Walk-through 5 of the spec, with the code the page gives."""
    note = make_note("Pha cà phê phin", body="Đun nước.\n\nRót chậm.")
    edit = owner.get(change_url(note)).content.decode()
    add = f"{MEDIA}add/?entry={note.pk}"
    assert f'<a href="{add}">Thêm ảnh</a>' in edit
    assert "Chưa có ảnh." in edit
    assert "Chép mã chèn</button>" not in edit

    added = owner.post(add, {"entry": note.pk, "pictures": [upload()], "caption": "Phin nhôm"})
    assert added["Location"] == change_url(note)
    picture = Media.objects.get()
    edit = owner.get(change_url(note)).content.decode()
    pasted = f"![Phin nhôm](anh:{picture.pk.hex[-12:]})"
    assert f'<img src="/api/media/{picture.pk}/small" width="80" alt="Phin nhôm">' in edit
    box = re.search(r'<input type="text" id="([^"]+)" value="([^"]+)"[^>]* readonly[^>]*>', edit)
    assert box is not None
    assert box[2] == pasted
    assert (
        f'<button type="button" data-copy-target="{box[1]}" data-copied-label="Đã chép." '
        'data-copy-failed-label="Bấm Ctrl+C để chép">Chép mã chèn</button>'
    ) in edit
    assert "vault/copy.js" in edit

    write(note, f"Đun nước.\n\n{pasted}\n\nRót chậm.")
    page = owner.get(read_url(note)).content.decode()
    assert f"<p>{shown(picture, 'Phin nhôm')}</p>" in page


@pytest.mark.parametrize(
    "caption", ["[1] bàn", "a ] b [", r"C:\anh\[x]", "\\", "](anh:0)", 'a "b" <c> & d', "[[Phin]]"]
)
def test_the_code_of_any_brackets_reads_back_to_the_picture(caption: str, owner: Client) -> None:
    note = make_note()
    picture = add_picture(note.pk, caption=caption)
    edit = owner.get(change_url(note)).content.decode()
    pasted = re.search(r'value="(!\[[^"]*)"', edit)
    assert pasted is not None
    write(note, unescape(pasted[1]))
    html = html_of(note)
    assert f'src="/api/media/{picture.pk}/small"' in html
    assert unescape(html.split("<br>")[1].removesuffix("</span></p>")) == caption


@pytest.mark.parametrize(
    "around",
    ["{}", "| A | B |\n| - | - |\n| {} | b |", "- {} rồi ` hết", "{} %% ẩn %% {}", "==a {} b=="],
    ids=["alone", "table", "list and backtick", "beside a comment", "highlighted"],
)
@pytest.mark.parametrize(
    "caption",
    [
        "50%% off", "a|b", "một ` hai", "*đậm*", "==tô==", "~~g~~", "a %%b%% c", "&amp;",
        "_n_ __m__", "$5$ $$6$$", "[^1] ^[x]", "[[Phin|x]]", "<b>x</b> <!-- y", r"a\|b \\ c\*",
        "\\", "``x``", "https://example.com/a_b_c", "Quán A, tầng 2. (#1) - 'x' \"y\"!",
    ],
)  # fmt: skip
def test_the_code_shows_the_caption_letter_by_letter(caption: str, around: str) -> None:
    note = make_note()
    picture = add_picture(note.pk, caption=caption)
    body = around.replace("{}", insert_code(picture.pk, caption))
    write(note, body)
    html = html_of(note)
    count = around.count("{}")
    assert [unescape(text) for text in re.findall(r"<br>(.*?)</span>", html)] == [caption] * count
    assert [unescape(text) for text in re.findall(r' alt="([^"]*)"', html)] == [caption] * count
    assert picture_codes(body) == {picture.pk.hex[-12:]}


def test_the_code_of_a_plain_caption_stays_readable() -> None:
    picture_id = new_id()
    end = f"](anh:{picture_id.hex[-12:]})"
    assert insert_code(picture_id, "Quán A, tầng 2.") == f"![Quán A, tầng 2.{end}"
    assert insert_code(picture_id, r"\`*_[]<>&~=%$|^") == (
        rf"![\\\`\*\_\[\]\<\>\&\~\=\%\$\|\^{end}"
    )


def test_the_box_is_not_sent_with_the_form(owner: Client) -> None:
    note = make_note()
    add_picture(note.pk)
    edit = owner.get(change_url(note)).content.decode()
    box = re.search(r'<input[^>]*value="!\[[^>]*>', edit)
    assert box is not None
    assert "name=" not in box[0]


def test_the_box_follows_the_mode_and_hides_the_trash(owner: Client) -> None:
    note = make_note()
    kept, trashed = add_picture(note.pk), add_picture(note.pk, color="blue")
    media.trash_media(trashed.pk, mode=PUBLIC, now=T0)
    edit = owner.get(change_url(note)).content.decode()
    assert f"/api/media/{kept.pk}/small" in edit
    assert str(trashed.pk) not in edit
    unlock(owner)
    assert f"/api/nsfw/media/{kept.pk}/small" in owner.get(change_url(note)).content.decode()


def test_a_new_note_is_saved_before_it_gets_pictures(owner: Client) -> None:
    page = owner.get("/admin/knowledge/note/add/").content.decode()
    assert "Lưu ghi chú trước, rồi thêm ảnh ở đây." in page
    assert "Thêm ảnh</a>" not in page
    refused = owner.post("/admin/knowledge/note/add/", {"name": ""}).content.decode()
    assert "Lưu ghi chú trước, rồi thêm ảnh ở đây." in refused


# --- moving a picture to the trash ---------------------------------------------------------


def test_the_question_says_that_the_picture_is_in_the_text(owner: Client) -> None:
    note = make_note("Pha phin")
    used, unused = add_picture(note.pk), add_picture(note.pk, color="blue")
    write(note, f"{code(used).upper().replace('ANH:', 'anh:')}\n\n```\n{code(unused)}\n```")
    label = "Ảnh của Pha phin (Ghi chú)"

    one = owner.get(f"{MEDIA}{used.pk}/delete/").content.decode()
    assert f"<li>{label}<br>{IN_TEXT}</li>" in one
    assert IN_TEXT not in owner.get(f"{MEDIA}{unused.pk}/delete/").content.decode()

    chosen = {"action": "delete_selected", "_selected_action": [str(used.pk), str(unused.pk)]}
    several = owner.post(MEDIA, chosen).content.decode()
    assert several.count(f"<li>{label}<br>{IN_TEXT}</li>") == 1
    assert several.count(f"<li>{label}</li>") == 1

    # It says so and does not refuse; what is in the trash is off the page by then.
    owner.post(MEDIA, {**chosen, "post": "yes"})
    assert Media.objects.filter(deleted_at__isnull=False).count() == 2
    assert IN_TEXT not in owner.get("/admin/trash/").content.decode()


def test_the_question_for_many_pictures_reads_each_text_once(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    notes = [make_note("Một"), make_note("Hai")]
    in_text, chosen = set(), []
    for note in notes:
        rows = []
        for batch in (10, 5):
            files = [
                upload(f"{n}.png", data=picture_bytes(size=(10 + batch, 10 + n)))
                for n in range(batch)
            ]
            rows += media.add_media(note.pk, mode=PUBLIC, files=files)
        write(note, "\n\n".join(code(row) for row in rows[::2]))
        in_text |= {row.pk for row in rows[::2]}
        chosen.append(rows)
    # A picture of a story beside them: its kind has no text to look in.
    story = add_picture(make_fiction("Truyện A").pk)

    parsed: list[str] = []
    parse = MARKDOWN.parse

    def counted(text: str) -> list[Token]:
        parsed.append(text)
        return parse(text)

    monkeypatch.setattr(MARKDOWN, "parse", counted)

    def ask(pictures: list[Media]) -> tuple[str, int]:
        parsed.clear()
        form = {
            "action": "delete_selected",
            "_selected_action": [str(row.pk) for row in (*pictures, story)],
        }
        with CaptureQueriesContext(connection) as queries:
            page = owner.post(MEDIA, form).content.decode()
        assert sorted(parsed) == sorted(
            Note.objects.filter(pk__in=[note.pk for note in notes]).values_list("body", flat=True)
        )
        return page, len(queries)

    _, few = ask([rows[0] for rows in chosen])
    page, many = ask([row for rows in chosen for row in rows])
    assert many == few
    lines = re.findall(r"<li>(Ảnh của .*?)</li>", page)
    ids = re.findall(r'name="_selected_action" value="([^"]+)"', page)
    assert len(lines) == len(ids) == 31
    told = {UUID(pk) for pk, line in zip(ids, lines, strict=True) if IN_TEXT in line}
    assert told == in_text


def test_a_picture_of_another_kind_has_no_such_line(owner: Client) -> None:
    story = make_fiction("Truyện A")
    picture = add_picture(story.pk)
    make_note(body=code(picture))
    page = owner.get(f"{MEDIA}{picture.pk}/delete/").content.decode()
    assert "Ảnh của Truyện A (Truyện)" in page
    assert IN_TEXT not in page


def test_the_question_escapes_the_name_of_the_note(owner: Client) -> None:
    note = make_note("<b>Phin</b>")
    picture = add_picture(note.pk)
    write(note, code(picture))
    page = owner.get(f"{MEDIA}{picture.pk}/delete/").content.decode()
    assert f"&lt;b&gt;Phin&lt;/b&gt; (Ghi chú)<br>{IN_TEXT}" in page
    assert "<b>Phin</b>" not in page
