from collections.abc import Mapping
from datetime import timedelta
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.knowledge import selectors, services
from apps.knowledge.displays import excerpt
from apps.knowledge.tests.factories import T0, make_note
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import ENTRY_ENTITY, Entry, NameLanguage, SyncChange, Tag
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE
BODY_ERROR = "Nội dung dài quá 200 000 ký tự. Hãy tách thành nhiều ghi chú."
TAG_ERROR = "Nhóm tag chỉ chọn một (như Kết thúc) chỉ nhận một tag cho mỗi mục."
T1 = T0 + timedelta(days=1)
T2 = T1 + timedelta(days=1)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("  ca\u0300\r\n  phê\rphin \n", "cà\n  phê\nphin"),
        ("\r\n\t ", ""),
        ("a" * 200_000, "a" * 200_000),
    ],
    ids=["NFC-and-line-breaks", "empty", "at-limit"],
)
def test_body_cleaning_preserves_markdown(raw: str, expected: str) -> None:
    assert services.clean_body(raw) == expected


def test_body_length_limit_has_the_owner_message() -> None:
    with pytest.raises(services.InvalidNoteBody) as caught:
        services.clean_body("a" * 200_001)
    assert caught.value.public_message == BODY_ERROR


@pytest.mark.parametrize(
    ("body", "expected"),
    [("", "—"), ("a\t\nb   c", "a b c"), ("x" * 80, "x" * 80), ("x" * 81, "x" * 80 + "…")],
)
def test_excerpt_is_one_line_at_most_80_characters_before_the_ellipsis(
    body: str, expected: str
) -> None:
    assert excerpt(body) == expected


@pytest.mark.django_db
def test_create_requires_a_name() -> None:
    with pytest.raises(vault.InvalidName):
        services.create_note(mode=PUBLIC, now=T0, names=[])
    assert not Entry.objects.filter(kind="knowledge.note").exists()


@pytest.mark.django_db
def test_create_stamps_the_note_and_makes_the_first_name_primary() -> None:
    note = services.create_note(
        mode=PUBLIC,
        now=T0,
        body=" \r\n# Cà phê\r\n ",
        names=[vault.NewName("Cà phê", NameLanguage.VI), vault.NewName("Coffee", NameLanguage.EN)],
    )
    assert note.kind == "knowledge.note"
    assert note.names.get(is_primary=True).text == "Cà phê"
    assert note.names.get(is_primary=False).text == "Coffee"
    assert note.body == "# Cà phê"
    changes = SyncChange.objects.filter(entity=ENTRY_ENTITY, entity_id=note.pk)
    assert changes.filter(base_rev__isnull=True).count() == 1
    assert changes.filter(rev=note.rev).count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("nsfw", "override", "effective", "error"),
    [
        (True, None, Sensitivity.PRIVATE, vault.PrivateRecordNeedsPrivateMode),
        (False, Sensitivity.PRIVATE, Sensitivity.PRIVATE, vault.PrivateRecordNeedsPrivateMode),
        (False, Sensitivity.PUBLIC, Sensitivity.PUBLIC, vault.PublicModeCanOnlyHide),
    ],
)
def test_sensitivity_choices_require_private_mode_to_create(
    nsfw: bool, override: Sensitivity | None, effective: Sensitivity, error: type[Exception]
) -> None:
    title = "Ghi chú CANARY-PRIVATE" if effective is Sensitivity.PRIVATE else "Ghi chú thử"
    names = [vault.NewName(title, NameLanguage.VI)]
    with pytest.raises(error):
        services.create_note(
            mode=PUBLIC, now=T0, names=names, nsfw=nsfw, sensitivity_override=override
        )
    assert not Entry.objects.filter(kind="knowledge.note").exists()
    assert not SyncChange.objects.exists()
    note = services.create_note(
        mode=PRIVATE, now=T0, names=names, nsfw=nsfw, sensitivity_override=override
    )
    assert vault_reads.annotated_sensitivity(note) is effective


@pytest.mark.django_db
@pytest.mark.parametrize("changes", [{}, {"body": "\r\n déjà "}, {"nsfw": True}, {"body": None}])
def test_update_leaves_the_revision_when_nothing_changes_or_input_is_invalid(
    changes: Mapping[str, object],
) -> None:
    note = make_note(body="déjà")
    before = SyncChange.objects.count()
    if "nsfw" in changes or changes.get("body", "") is None:
        with pytest.raises(services.InvalidNoteBody):
            services.update_note(note.pk, mode=PUBLIC, now=T1, changes=changes)
    else:
        services.update_note(note.pk, mode=PUBLIC, now=T1, changes=changes)
    assert selectors.get_note(note.pk, mode=PUBLIC).rev == note.rev
    assert SyncChange.objects.count() == before


@pytest.mark.django_db
@pytest.mark.parametrize("state", ["hidden", "trashed", "missing"])
def test_update_resolves_only_live_visible_notes(state: str) -> None:
    entry_id = new_id()
    if state == "hidden":
        entry_id = make_note("Ghi chú CANARY-PRIVATE", nsfw=True).pk
    elif state == "trashed":
        note = make_note()
        vault.trash_entry(note.pk, mode=PUBLIC, now=T0)
        entry_id = note.pk
    with pytest.raises(vault_reads.EntryNotFound):
        services.update_note(entry_id, mode=PUBLIC, now=T1, changes={"body": "Mới"})


@pytest.mark.django_db
def test_list_breaks_update_ties_by_creation_then_id() -> None:
    older = make_note(at=T0)
    newer = make_note(at=T1)
    latest = make_note(at=T2)
    same_times = make_note(at=T2)
    for note, updated in [(older, T2), (newer, T2), (latest, T2), (same_times, T2)]:
        edited = services.update_note(note.pk, mode=PUBLIC, now=updated, changes={"body": "Mới"})
        assert edited.rev != note.rev
        assert edited.updated_at == T2
    last_created = sorted([latest.pk, same_times.pk], reverse=True)
    assert [note.pk for note in selectors.list_notes(mode=PUBLIC)] == [
        *last_created,
        newer.pk,
        older.pk,
    ]
    services.update_note(
        older.pk, mode=PUBLIC, now=T2 + timedelta(seconds=1), changes={"body": "Mới hơn"}
    )
    assert selectors.list_notes(mode=PUBLIC).first() == older


@pytest.mark.django_db
def test_list_combines_tags_with_and_and_filters_either_favorite_value() -> None:
    both = make_note()
    first_only = make_note()
    ids = [Tag.objects.get(name=name).pk for name in ("HE", "1v1")]
    vault.set_entry_tags(both.pk, ids, mode=PRIVATE, now=T0)
    vault.set_entry_tags(first_only.pk, ids[:1], mode=PRIVATE, now=T0)
    vault.set_favorite(both.pk, favorite=True, mode=PRIVATE, now=T0)
    assert list(selectors.list_notes(mode=PUBLIC, tag_ids=ids)) == [both]
    assert list(selectors.list_notes(mode=PUBLIC, favorite=True)) == [both]
    assert list(selectors.list_notes(mode=PUBLIC, favorite=False)) == [first_only]
    assert not selectors.list_notes(mode=PUBLIC, tag_ids=ids, favorite=False).exists()


@pytest.mark.django_db
@settings(max_examples=20, deadline=None)
@given(
    st.lists(
        st.tuples(st.booleans(), st.sampled_from([None, *Sensitivity]), st.booleans()),
        min_size=1,
        max_size=6,
    )
)
def test_filtered_public_list_matches_the_list_after_hidden_notes_are_deleted(
    flags: list[tuple[bool, Sensitivity | None, bool]],
) -> None:
    tag_id = Tag.objects.get(name="1v1").pk
    hidden = []
    for nsfw, override, favorite in flags:
        is_hidden = nsfw or override is Sensitivity.PRIVATE
        text = "Ghi chú CANARY-PRIVATE" if is_hidden else "Ghi chú thử"
        note = make_note(text, body=text, nsfw=nsfw, override=override)
        vault.tag_entry(note.pk, tag_id, mode=PRIVATE, now=T0)
        vault.set_favorite(note.pk, favorite=favorite, mode=PRIVATE, now=T0)
        if is_hidden:
            hidden.append(note.pk)

    def filtered_ids(favorite: bool | None) -> list[UUID]:
        notes = selectors.list_notes(mode=PUBLIC, favorite=favorite, tag_ids=[tag_id])
        return list(notes.values_list("pk", flat=True))

    before = {favorite: filtered_ids(favorite) for favorite in (None, True, False)}
    assert all(set(ids).isdisjoint(hidden) for ids in before.values())
    Entry.objects.filter(pk__in=hidden).delete()
    assert before == {favorite: filtered_ids(favorite) for favorite in before}


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("text", "language", "same_row"),
    [
        ("Cà phê", NameLanguage.JA, "primary"),
        ("cafe", NameLanguage.EN, "alias"),
        ("Phin nhôm", NameLanguage.JA, "new"),
    ],
)
def test_rename_keeps_or_replaces_the_primary_and_stamps_once(
    text: str, language: NameLanguage, same_row: str
) -> None:
    note = services.create_note(
        mode=PUBLIC,
        now=T0,
        names=[vault.NewName("cà phê", NameLanguage.JA), vault.NewName("Cafe", NameLanguage.EN)],
    )
    primary, alias = note.names.get(is_primary=True), note.names.get(is_primary=False)
    before = SyncChange.objects.count()
    vault.rename_entry(note.pk, mode=PUBLIC, now=T1, text=text)
    named = note.names.get(is_primary=True)
    assert (named.text, named.language) == (text, language)
    if same_row == "primary":
        assert named.pk == primary.pk
    elif same_row == "alias":
        assert named.pk == alias.pk
    else:
        assert named.pk not in {primary.pk, alias.pk}
    if same_row != "primary":
        assert not note.names.filter(pk=primary.pk).exists()
    assert SyncChange.objects.count() == before + 1


@pytest.mark.django_db
def test_rename_to_the_same_cleaned_name_writes_nothing() -> None:
    note = make_note("Cà phê")
    before = SyncChange.objects.count()
    vault.rename_entry(note.pk, mode=PUBLIC, now=T1, text=" Ca\u0300 phê ")
    assert selectors.get_note(note.pk, mode=PUBLIC).rev == note.rev
    assert SyncChange.objects.count() == before


@pytest.mark.django_db
def test_rename_refuses_an_invalid_title() -> None:
    note = make_note()
    with pytest.raises(vault.InvalidName):
        vault.rename_entry(note.pk, mode=PUBLIC, now=T1, text="???")
    assert selectors.get_note(note.pk, mode=PUBLIC).rev == note.rev


@pytest.mark.django_db
def test_rename_cannot_reach_a_hidden_entry() -> None:
    note = make_note("Ghi chú CANARY-PRIVATE", nsfw=True)
    with pytest.raises(vault_reads.EntryNotFound):
        vault.rename_entry(note.pk, mode=PUBLIC, now=T1, text="Tên khác")


@pytest.mark.django_db
def test_replace_tags_writes_one_stamp_and_keeps_unchanged_links() -> None:
    note = make_note()
    he, be, shared = [Tag.objects.get(name=name).pk for name in ("HE", "BE", "1v1")]
    keep = vault.tag_entry(note.pk, shared, mode=PRIVATE, now=T0)
    vault.tag_entry(note.pk, he, mode=PRIVATE, now=T0)
    before = SyncChange.objects.count()
    vault.set_entry_tags(note.pk, [be, shared], mode=PRIVATE, now=T1)
    assert {tag.pk for tag in vault_reads.list_entry_tags(note.pk, mode=PRIVATE)} == {be, shared}
    assert note.tag_links.filter(pk=keep.pk).exists()
    updated = selectors.get_note(note.pk, mode=PRIVATE)
    assert SyncChange.objects.count() == before + 1
    vault.set_entry_tags(note.pk, [shared, be, be], mode=PUBLIC, now=T2)
    assert selectors.get_note(note.pk, mode=PUBLIC).rev == updated.rev
    assert SyncChange.objects.count() == before + 1


@pytest.mark.django_db
def test_replace_tags_rejects_two_of_a_single_choice_group_before_writing() -> None:
    note = make_note()
    existing = Tag.objects.get(name="1v1")
    vault.tag_entry(note.pk, existing.pk, mode=PRIVATE, now=T0)
    he, be = [Tag.objects.get(name=name).pk for name in ("HE", "BE")]
    before = SyncChange.objects.count()
    with pytest.raises(vault.OneTagPerGroup) as caught:
        vault.set_entry_tags(note.pk, [he, be], mode=PRIVATE, now=T1)
    assert caught.value.public_message == TAG_ERROR
    assert vault_reads.list_entry_tags(note.pk, mode=PRIVATE) == [existing]
    assert SyncChange.objects.count() == before


@pytest.mark.django_db
def test_replace_tags_treats_hidden_and_unknown_tags_alike_and_keeps_private_links() -> None:
    group = vault.create_group(mode=PRIVATE, name="Nhóm CANARY-PRIVATE")
    secret = vault.create_tag(group.pk, mode=PRIVATE, name="Tag CANARY-PRIVATE")
    hidden = make_note("Ghi chú CANARY-PRIVATE", nsfw=True)
    vault.tag_entry(hidden.pk, secret.pk, mode=PRIVATE, now=T0)
    shown = make_note()
    for tag_id in (secret.pk, new_id()):
        with pytest.raises(vault_reads.TagNotFound):
            vault.set_entry_tags(shown.pk, [tag_id], mode=PUBLIC, now=T1)
    with pytest.raises(vault_reads.EntryNotFound):
        vault.set_entry_tags(hidden.pk, [], mode=PUBLIC, now=T1)
    vault.set_entry_tags(shown.pk, [], mode=PUBLIC, now=T1)
    assert vault_reads.list_entry_tags(hidden.pk, mode=PRIVATE) == [secret]
    assert vault_reads.list_entry_tags(shown.pk, mode=PUBLIC) == []
