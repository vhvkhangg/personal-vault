import pytest
from django.test import Client

from apps.knowledge.models import Note
from apps.vault import services as vault
from apps.vault.models import Entry, NameLanguage, SyncChange, Tag
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client, unlock

JSON = "application/json"
NOTES = "/api/notes"
TITLE = "Cách pha cà phê phin"
BODY = "## Dụng cụ\n- Phin nhôm\n- 20 g cà phê"

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def add_note(owner: Client, title: str = TITLE, body: str = BODY, **fields: object) -> str:
    response = owner.post(
        NOTES,
        {"names": [{"text": title, "language": "vi"}], "body": body, **fields},
        content_type=JSON,
    )
    assert response.status_code == 201
    entry_id: str = response.json()["id"]
    return entry_id


def test_create_detail_and_patch_return_raw_cleaned_markdown(owner: Client) -> None:
    entry_id = add_note(owner, body="  ## Dụng cụ\r\n- Phin nhôm ")
    url = f"{NOTES}/{entry_id}"
    assert owner.get(url).json() == {
        "id": entry_id,
        "kind": "knowledge.note",
        "rating": None,
        "favorite": False,
        "sensitivity": "PUBLIC",
        "name": TITLE,
        "body": "## Dụng cụ\n- Phin nhôm",
    }
    edited = owner.patch(url, {"body": " <b>markdown</b> "}, content_type=JSON)
    assert edited.status_code == 200
    assert edited.json()["body"] == "<b>markdown</b>"
    same = owner.patch(url, {}, content_type=JSON)
    assert same.json() == edited.json()
    invalid = owner.patch(url, {"name": "Tên khác"}, content_type=JSON)
    assert invalid.status_code in (400, 422)
    assert owner.get(url).json() == same.json()


def test_body_limit_is_a_fixed_error_on_create_and_patch(owner: Client) -> None:
    invalid = "x" * 200_001
    response = owner.post(
        NOTES, {"names": [{"text": TITLE, "language": "vi"}], "body": invalid}, content_type=JSON
    )
    entry_id = add_note(owner)
    edited = owner.patch(f"{NOTES}/{entry_id}", {"body": invalid}, content_type=JSON)
    for rejected in (response, edited):
        assert rejected.status_code == 400
        assert rejected.json() == {
            "detail": "Nội dung dài quá 200 000 ký tự. Hãy tách thành nhiều ghi chú."
        }


def test_http_list_is_paginated_and_combines_tag_and_favorite_filters(owner: Client) -> None:
    shown = add_note(owner)
    add_note(owner, "Công thức khác")
    he, shared = [Tag.objects.get(name=name).pk for name in ("HE", "1v1")]
    unlock(owner)
    for tag in (he, shared):
        response = owner.put(f"/api/entries/{shown}/tags/{tag}")
        assert response.status_code == 204
    assert (
        owner.put(
            f"/api/entries/{shown}/favorite", {"favorite": True}, content_type=JSON
        ).status_code
        == 200
    )
    data = owner.get(f"{NOTES}?tags={he}&tags={shared}&favorite=true&limit=1").json()
    assert data["count"] == 1
    assert [entry["id"] for entry in data["items"]] == [shown]
    assert owner.get(NOTES, {"limit": 1, "offset": 1}).json()["count"] == 2


def test_http_private_and_trashed_notes_look_missing(owner: Client) -> None:
    shown = add_note(owner)
    unlock(owner)
    hidden = add_note(owner, "Ghi chú CANARY-PRIVATE", "Bí mật CANARY-PRIVATE", nsfw=True)
    trashed = add_note(owner, "Ghi chú đã xóa")
    assert owner.post(f"/api/entries/{trashed}/trash").status_code == 200
    assert owner.post("/api/privacy/lock").status_code == 204
    assert [row["id"] for row in owner.get(NOTES).json()["items"]] == [shown]
    for entry_id in (hidden, trashed, str(new_id())):
        url = f"{NOTES}/{entry_id}"
        for response in (owner.get(url), owner.patch(url, {"body": "Mới"}, content_type=JSON)):
            assert (response.status_code, response.json()) == (404, {"detail": "Không tìm thấy."})


def test_module_search_finds_the_body_and_current_title(owner: Client) -> None:
    entry_id = add_note(owner)
    note = Entry.objects.get(pk=entry_id)
    vault.rename_entry(
        note.pk, mode=PrivacyMode.PUBLIC, now=note.updated_at, text="Pha cà phê phin"
    )
    assert (
        owner.patch(
            f"{NOTES}/{entry_id}", {"body": f"{BODY}\n- Nước 92 °C"}, content_type=JSON
        ).status_code
        == 200
    )

    def found(term: str) -> list[str]:
        response = owner.post(
            "/api/search/module", {"module": "knowledge", "text": term}, content_type=JSON
        )
        assert response.status_code == 200
        return [row["id"] for row in response.json()["items"]]

    assert found("nước 92") == [entry_id]
    assert found("pha cà phê phin") == [entry_id]
    assert found(TITLE) == []
    unlock(owner)
    hidden = add_note(
        owner,
        "Ghi chú CANARY-PRIVATE",
        "Sổ tay bí mật CANARY-PRIVATE",
        sensitivity_override="PRIVATE",
    )
    assert found("sổ tay bí mật") == [hidden]
    owner.post("/api/privacy/lock")
    assert found("sổ tay bí mật") == []


def test_dedup_warns_for_the_note_kind_but_duplicate_titles_can_be_saved(owner: Client) -> None:
    first = add_note(owner, "Pha cà phê phin")
    payload = {"text": "pha cà phê phin", "kind": "knowledge.note"}
    result = owner.post("/api/dedup", payload, content_type=JSON).json()
    assert [row["entry_id"] for row in result["exact"]] == [first]
    assert add_note(owner, "pha cà phê phin") != first


def test_export_has_the_requested_columns_and_only_public_rows(owner: Client) -> None:
    from datetime import UTC, datetime

    from apps.knowledge.tests.factories import make_note

    note = make_note(
        "Bài thử", body="Dòng một\nDòng hai", at=datetime(2026, 12, 12, 20, tzinfo=UTC)
    )
    make_note("Ánh sáng")
    make_note("Ghi chú CANARY-PRIVATE", body="Nội dung CANARY-PRIVATE", nsfw=True)
    vault.add_name(
        note.pk,
        mode=PrivacyMode.PRIVATE,
        text="Draft",
        language=NameLanguage.EN,
        primary=False,
        now=note.updated_at,
    )
    vault.tag_entry(
        note.pk, Tag.objects.get(name="HE").pk, mode=PrivacyMode.PRIVATE, now=note.updated_at
    )
    vault.set_favorite(note.pk, mode=PrivacyMode.PRIVATE, favorite=True, now=note.updated_at)
    response = owner.get("/api/export/notes")
    assert response.status_code == 200
    assert response["Content-Disposition"] == 'attachment; filename="notes.md"'
    text = response.content.decode()
    assert "| Tiêu đề | Tên khác | Tag | Yêu thích | Cập nhật | Nội dung |" in text
    assert "| Bài thử | Draft | HE | ★ | 13/12/2026 | Dòng một Dòng hai |" in text
    assert text.index("| Ánh sáng |") < text.index("| Bài thử |")
    assert "CANARY-PRIVATE" not in text
    assert "Điểm" not in text


def test_create_note_refuses_unknown_keys_and_creates_private_in_one_step(owner: Client) -> None:
    base = {"names": [{"text": "Ghi chú CANARY-PRIVATE", "language": "vi"}], "body": ""}
    pin = owner.post(NOTES, {**base, "sensitivity_override": "PUBLIC"}, content_type=JSON)
    assert (pin.status_code, pin.json()) == (
        400,
        {"detail": vault.PublicModeCanOnlyHide.public_message},
    )
    typo = owner.post(NOTES, {**base, "sensitivity_overide": "PRIVATE"}, content_type=JSON)
    assert typo.status_code == 422
    assert not Note.objects.exists()

    unlock(owner)
    created = owner.post(NOTES, {**base, "sensitivity_override": "PRIVATE"}, content_type=JSON)
    assert created.status_code == 201
    note_id = created.json()["id"]
    assert created.json()["sensitivity"] == "PRIVATE"
    note = Note.objects.get(pk=note_id)
    assert note.sensitivity_override == Sensitivity.PRIVATE
    assert SyncChange.objects.filter(entity_id=note.pk).count() == 2
    assert owner.post("/api/privacy/lock").status_code == 204
    assert owner.get(f"{NOTES}/{note_id}").status_code == 404
