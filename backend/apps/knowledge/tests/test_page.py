"""A note laid out: "Xem trình bày" and `GET /api/notes/{id}/page`
(docs/modules/small-gaps.md → 2. Notes)."""

import re
from datetime import timedelta

import pytest
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.fiction.tests.factories import make_fiction
from apps.knowledge.models import Note
from apps.knowledge.page import note_page
from apps.knowledge.tests.factories import T0, make_note
from apps.vault import services as vault
from apps.vault.models import NameLanguage
from apps.vault.selectors import EntryNotFound
from apps.vault.tests.factories import force_nsfw
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PUBLIC = PrivacyMode.PUBLIC
BEANS = "Chọn hạt cà phê"
BREW = "Pha cà phê phin"
LINK = 'rel="noopener noreferrer"'
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def html_of(body: str) -> str:
    return note_page(make_note(BREW, body=body).pk, mode=PUBLIC).html


def read_url(note: Note) -> str:
    return f"/admin/knowledge/note/read/{note.pk}"


def change_url(note: Note) -> str:
    return f"/admin/knowledge/note/{note.pk}/change/"


# --- the text ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("## Dụng cụ", '<h2 id="h-1">Dụng cụ</h2>'),
        ("**đậm** *nghiêng* ~~gạch~~", "<strong>đậm</strong> <em>nghiêng</em> <s>gạch</s>"),
        ("- Phin", "<li>Phin</li>"),
        ("| A |\n| - |\n| b |", "<td>b</td>"),
        ("> trích", "<blockquote>"),
        ("`mã`", "<code>mã</code>"),
        ("[web](https://example.com)", 'href="https://example.com" class="external-link"'),
        ("> [!note] Nhớ\n> chữ", '<div class="callout" data-callout="note">'),
        ("> [!note]- Nhớ\n> chữ", '<summary class="callout-title">Nhớ</summary>'),
        ("==tô sáng==", "<mark>tô sáng</mark>"),
        ("- [ ] rửa\n- [x] xay", "☐ rửa"),
        ("chữ[^1]\n\n[^1]: nguồn", '<section class="footnotes">'),
        ("$x^2$", '<span class="math math-inline">x^2</span>'),
        ("```mermaid\ngraph\n```", '<pre class="mermaid">graph\n</pre>'),
        ("chữ #tag", "<p>chữ #tag</p>"),
    ],
)
def test_each_form_of_the_spec_is_laid_out(body: str, expected: str) -> None:
    assert expected in html_of(body)


def test_comments_and_properties_are_not_shown() -> None:
    assert html_of("---\nkhoa: giau\n---\nchữ %% giau %%") == "<p>chữ</p>"


def test_a_link_leads_to_the_note_under_its_title_of_now() -> None:
    beans = make_note("Chọn hạt", body="# Vườn\n\n## Rang\n\n## Rang")
    vault.add_name(
        beans.pk, mode=PUBLIC, text=BEANS, language=NameLanguage.VI, primary=False, now=T0
    )
    html = html_of(
        f"[[{BEANS}]]\n\n[[{BEANS}|hạt]]\n\n[[{BEANS}#rang]]\n\n[[{BEANS}#rang|R]]\n\n"
        f"[[{BEANS}#Xay]]\n\n![[{BEANS}]]\n\n![[{BEANS}#rang]]"
    )
    at = f'<a href="{beans.pk}'
    assert html.split("\n") == [
        f'<p>{at}" class="internal-link" {LINK}>Chọn hạt</a></p>',
        f'<p>{at}" class="internal-link" {LINK}>hạt</a></p>',
        f'<p>{at}#h-2" class="internal-link" {LINK}>Chọn hạt &gt; rang</a></p>',
        f'<p>{at}#h-2" class="internal-link" {LINK}>R</a></p>',
        f'<p>{at}" class="internal-link missing-heading" '
        f'title="Ghi chú có, mục nhỏ này không có" {LINK}>Chọn hạt &gt; Xay</a></p>',
        f'<p>{at}" class="internal-link embed-link" {LINK}>Chọn hạt</a> (nhúng)</p>',
        f'<p>{at}#h-2" class="internal-link embed-link" {LINK}>Chọn hạt &gt; rang</a> (nhúng)</p>',
    ]


def test_an_embedded_note_does_not_bring_its_text() -> None:
    make_note(BEANS, body="Rang vừa tay")
    assert "Rang vừa tay" not in html_of(f"![[{BEANS}]]")


def test_a_link_into_the_note_itself() -> None:
    note = make_note(BREW, body=f"# Rót\n\n[[#Rót]] [[#Chờ]] [[{BREW}#rót]] [đây](#R%C3%B3t)")
    html = note_page(note.pk, mode=PUBLIC).html
    assert f'<a href="#h-1" class="internal-link" {LINK}>Rót</a>' in html
    assert f'<a href="#h-1" class="internal-link" {LINK}>{BREW} &gt; rót</a>' in html
    assert f'<a href="#h-1" class="internal-link" {LINK}>đây</a>' in html
    assert 'title="Ghi chú có, mục nhỏ này không có"' in html


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ("[[Lạc]]", '<span class="missing-link" title="Chưa có ghi chú này">Lạc</span>'),
        ("[[Lạc#M|chữ]]", '<span class="missing-link" title="Chưa có ghi chú này">chữ</span>'),
        ("[[???]]", '<span class="missing-link" title="Chưa có ghi chú này">???</span>'),
        (
            "[bảng](Bang/Gia.xlsx)",
            '<span class="file-link" title="Không phải ghi chú, app không mở được.">bảng</span>',
        ),
        (
            f"[hạt]({BEANS.replace(' ', '%20')}.md)",
            '<span class="file-link" title="Không phải ghi chú, app không mở được.">hạt</span>',
        ),
        (
            "![phin](phin%20%7B1%7D.jpg)",
            '<span class="file-embed">Tệp phin {1}.jpg: app không mở được.</span>',
        ),
        (
            "![phin](https://example.com/a.jpg)",
            '<span class="remote-image" title="Ảnh ngoài app, không tải.">phin</span>',
        ),
    ],
)
def test_what_the_app_cannot_open_says_so(body: str, expected: str) -> None:
    make_note(BEANS)
    html = html_of(body)
    assert html == f"<p>{expected}</p>"


@pytest.mark.parametrize(
    "body",
    [
        "<script>alert(1)</script>",
        '<img src="https://example.com/a.jpg" onerror="alert(1)">',
        '<iframe src="https://example.com"></iframe>',
        "[x](javascript:alert(1))",
        '<a href="javascript:alert(1)">x</a>',
        "![x](https://example.com/a.jpg)",
        '<b style="background: url(https://example.com/a.jpg)">x</b>',
        '[[<img src="https://example.com/a.jpg">]]',
    ],
)
def test_nothing_is_run_or_loaded(body: str, owner: Client) -> None:
    note = make_note(BREW, body=body)
    page = owner.get(read_url(note)).content.decode()
    laid_out = page[page.index('class="reader-html"') : page.index("</article>")]
    for form in ("<script", "<img", "<iframe", "javascript:", "onerror=", "url("):
        assert form not in laid_out, form


def test_two_notes_that_link_to_each_other() -> None:
    beans = make_note(BEANS, body=f"[[{BREW}]]")
    brew = make_note(BREW, body=f"![[{BEANS}]]")
    page = note_page(brew.pk, mode=PUBLIC)
    assert page.title == BREW
    assert [found.id for found in page.links] == [beans.pk]
    assert [found.id for found in page.backlinks] == [beans.pk]
    assert f'href="{beans.pk}"' in page.html


def test_the_queries_do_not_grow_with_the_links() -> None:
    for number in range(20):
        make_note(f"Ghi chú {number}", body=f"# Mục\n\n[[{BREW}]]")
    few = make_note(BREW, body="[[Ghi chú 1]] [[Ghi chú 2#Mục]]")
    many = make_note(
        "Mục lục", body="\n".join(f"[[Ghi chú {n % 40}#Mục]] [[Ghi chú {n}]]" for n in range(150))
    )
    counts = []
    for note in (few, many):
        with CaptureQueriesContext(connection) as queries:
            page = note_page(note.pk, mode=PUBLIC)
        counts.append(len(queries))
    assert counts[0] == counts[1]
    assert len(page.links) == 20


def test_other_texts_are_read_only_for_a_link_to_a_heading() -> None:
    make_note(BEANS, body="# Rang")
    counts = []
    for title, body in (("Một", f"[[{BEANS}]]"), ("Hai", f"[[{BEANS}#Rang]]")):
        note = make_note(title, body=body)
        with CaptureQueriesContext(connection) as queries:
            note_page(note.pk, mode=PUBLIC)
        counts.append(len(queries))
    assert counts[1] == counts[0] + 1


@pytest.mark.parametrize("state", ["hidden", "trashed", "missing"])
def test_a_note_that_is_not_there_has_no_page(state: str, owner: Client) -> None:
    note = make_note("Ghi chú CANARY-PRIVATE")
    entry_id = note.pk
    if state == "hidden":
        force_nsfw(note)
    elif state == "trashed":
        vault.trash_entry(note.pk, mode=PUBLIC, now=T0)
    else:
        entry_id = new_id()
    with pytest.raises(EntryNotFound):
        note_page(entry_id, mode=PUBLIC)
    answer = owner.get(f"/api/notes/{entry_id}/page")
    assert (answer.status_code, answer.json()) == (404, {"detail": "Không tìm thấy."})
    shown = owner.get(f"/admin/knowledge/note/read/{entry_id}")
    assert shown.status_code == 404
    assert "CANARY-PRIVATE" not in shown.content.decode()


# --- the API -------------------------------------------------------------------------------


def test_the_api_answers_the_page(owner: Client) -> None:
    beans = make_note(BEANS)
    brew = make_note(BREW, body=f"Xem thêm [[{BEANS}]] và [[Lạc]]")
    answer = owner.get(f"/api/notes/{brew.pk}/page")
    assert answer.status_code == 200
    assert answer.json() == {
        "html": f'<p>Xem thêm <a href="{beans.pk}" class="internal-link" {LINK}>{BEANS}</a> và '
        '<span class="missing-link" title="Chưa có ghi chú này">Lạc</span></p>',
        "links": [{"id": str(beans.pk), "name": BEANS}],
        "backlinks": [],
    }
    assert owner.get(f"/api/notes/{beans.pk}/page").json() == {
        "html": "",
        "links": [],
        "backlinks": [{"id": str(brew.pk), "name": BREW}],
    }


def test_a_hidden_entry_with_the_title_of_a_link_changes_no_answer(owner: Client) -> None:
    note = make_note(BREW, body=f"[[{BEANS}]]")
    addresses = (f"/api/notes/{note.pk}/page", read_url(note), change_url(note))

    def answers() -> list[str]:
        text = [owner.get(address).content.decode() for address in addresses]
        return [re.sub(r'name="csrfmiddlewaretoken" value="\w+"', "", page) for page in text]

    before = answers()
    story = make_fiction(BEANS, nsfw=True)
    vault.add_name(
        story.pk, mode=PrivacyMode.PRIVATE, text="CANARY-PRIVATE", language=NameLanguage.VI,
        primary=False, now=T0,
    )  # fmt: skip
    hidden = make_note(BEANS, body=f"CANARY-PRIVATE [[{BREW}]]")
    force_nsfw(hidden)
    assert answers() == before
    assert not [page for page in before if str(story.pk) in page or str(hidden.pk) in page]


# --- the admin -----------------------------------------------------------------------------


def test_walkthrough_two_linked_notes_in_the_admin(owner: Client) -> None:
    """Walk-through 4 of the spec, and the title that changes afterwards."""
    for title, body in ((BEANS, "Rang vừa."), (BREW, f"Xem thêm [[{BEANS}]]")):
        added = owner.post("/admin/knowledge/note/add/", {"name": title, "body": body})
        assert added.status_code == 302
    beans = Note.objects.get(names__text=BEANS)
    brew = Note.objects.get(names__text=BREW)

    edit = owner.get(change_url(brew)).content.decode()
    assert f'<a href="{read_url(brew)}">Xem trình bày</a>' in edit
    assert f'Liên kết tới: <a href="{read_url(beans)}">{BEANS}</a>' in edit
    assert "Được nhắc tới trong" not in edit

    page = owner.get(read_url(brew)).content.decode()
    assert "<title>Ghi chú</title>" in page
    assert f"<h1>{BREW}</h1>" in page
    assert f'Xem thêm <a href="{beans.pk}" class="internal-link"' in page  # beside this page
    assert f'<a href="{change_url(brew)}">Sửa ghi chú</a>' in page
    assert f'Liên kết tới: <a href="{read_url(beans)}">{BEANS}</a>' in page
    assert "Được nhắc tới trong" not in page

    for address in (read_url(beans), change_url(beans)):
        told = owner.get(address).content.decode()
        assert f'Được nhắc tới trong: <a href="{read_url(brew)}">{BREW}</a>' in told
        assert "Liên kết tới:" not in told

    vault.rename_entry(beans.pk, mode=PUBLIC, now=T0, text="Chọn hạt")
    page = owner.get(read_url(brew)).content.decode()
    assert re.search(rf'<a href="{beans.pk}" class="internal-link"[^>]*>Chọn hạt</a>', page)


def test_the_add_page_has_no_lists_and_no_button(owner: Client) -> None:
    page = owner.get("/admin/knowledge/note/add/").content.decode()
    assert ">Xem trình bày</a>" not in page  # the help of Nội dung names the button
    assert "/note/read/" not in page
    assert "Liên kết tới" not in page


def test_an_empty_note_says_so(owner: Client) -> None:
    page = owner.get(read_url(make_note())).content.decode()
    assert "Ghi chú này chưa có nội dung." in page


def test_both_pages_of_each_note_of_a_shared_title_say_so(owner: Client) -> None:
    first, second = make_note(BEANS), make_note(BEANS, at=T0 + timedelta(days=1))
    said = f"Có 2 ghi chú cùng tên “{BEANS}”; liên kết mở ghi chú sửa gần nhất."
    pages = [address(note) for note in (first, second) for address in (read_url, change_url)]
    assert not [url for url in pages if said in owner.get(url).content.decode()]
    make_note(BREW, body=f"[[{BEANS}]]")
    assert [url for url in pages if said in owner.get(url).content.decode()] == pages


def test_titles_are_escaped_on_both_pages(owner: Client) -> None:
    odd = make_note("<b>Hạt</b> & phin")
    source = make_note(BREW, body="[[<b>Hạt</b> & phin]]")
    for address in (read_url(source), change_url(source), read_url(odd)):
        page = owner.get(address).content.decode()
        assert "&lt;b&gt;Hạt&lt;/b&gt; &amp; phin" in page
        assert "<b>Hạt</b>" not in page


def test_the_page_reads_only_and_needs_the_login(owner: Client) -> None:
    note = make_note(BREW)
    assert owner.post(read_url(note)).status_code == 405
    assert Client().get(read_url(note)).status_code == 302
    unlock(owner)
    assert owner.get(read_url(note)).status_code == 200


def test_the_help_of_the_text_matches_the_spec(owner: Client) -> None:
    form = owner.get("/admin/knowledge/note/add/").context["adminform"].form
    assert form.fields["body"].help_text == (
        "Viết bằng markdown, ví dụ: ## Tiêu đề nhỏ, - gạch đầu dòng, **chữ đậm**. Để trống được. "
        "Lưu xong, bấm “Xem trình bày” để xem bản đã trình bày. "
        "Dùng được cú pháp Obsidian: [[Tiêu đề]] để liên kết sang ghi chú khác, ==tô sáng==, "
        "- [ ] việc cần làm, > [!note] khung ghi chú. "
        "Chèn ảnh: thêm ảnh trước, rồi bấm “Chép mã chèn”."
    )
