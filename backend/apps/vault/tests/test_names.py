from datetime import UTC, datetime
from uuid import UUID

import pytest

from apps.vault import services
from apps.vault.models import Entry, EntryName, NameLanguage
from apps.vault.selectors import EntryNotFound, list_names
from apps.vault.tests.factories import PRIVATE_KIND, PUBLIC_KIND, make_entry
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def add(entry_id: UUID, text: str, *, primary: bool = False, mode: PrivacyMode = PRIVATE,
        language: NameLanguage = NameLanguage.VI) -> EntryName:  # fmt: skip
    return services.add_name(
        entry_id, mode=mode, text=text, language=language, primary=primary, now=T0
    )


@pytest.mark.django_db
def test_first_name_becomes_primary_and_is_stored_normalised() -> None:
    entry = make_entry()
    name = add(entry.pk, "  Đấu Phá Thương Khung! ")
    assert name.is_primary
    assert name.text == "Đấu Phá Thương Khung!"
    assert name.normalized == "đấu phá thương khung"


@pytest.mark.django_db
def test_add_names_makes_the_first_primary_and_keeps_input_order() -> None:
    entry = make_entry()
    names = [
        services.NewName("Tên chính", NameLanguage.VI),
        services.NewName("Third by alphabet", NameLanguage.EN),
        services.NewName("First by alphabet", NameLanguage.EN),
    ]

    services.add_names(entry.pk, names, mode=PRIVATE, now=T0)

    stored = list(list_names(entry.pk, mode=PRIVATE))
    assert [(name.text, name.language) for name in stored] == [
        (name.text, name.language) for name in names
    ]
    assert [name.is_primary for name in stored] == [True, False, False]


@pytest.mark.django_db
def test_add_names_rolls_back_if_a_later_name_is_invalid() -> None:
    entry = make_entry()
    names = [services.NewName("Tên chính", NameLanguage.VI), services.NewName("!", NameLanguage.VI)]

    with pytest.raises(services.InvalidName):
        services.add_names(entry.pk, names, mode=PRIVATE, now=T0)

    assert not list_names(entry.pk, mode=PRIVATE).exists()
    entry.refresh_from_db()
    assert entry.updated_at != T0


@pytest.mark.django_db
def test_only_one_primary_name() -> None:
    entry = make_entry()
    first = add(entry.pk, "Tên một")
    second = add(entry.pk, "Tên hai", primary=True)
    first.refresh_from_db()
    assert second.is_primary
    assert not first.is_primary
    services.set_primary_name(first.pk, mode=PRIVATE, now=T0)
    second.refresh_from_db()
    first.refresh_from_db()
    assert first.is_primary
    assert not second.is_primary


@pytest.mark.django_db
def test_same_name_twice_on_one_entry_is_refused() -> None:
    entry = make_entry()
    add(entry.pk, "Tên một")
    with pytest.raises(services.DuplicateName):
        add(entry.pk, "TÊN MỘT!")


@pytest.mark.django_db
def test_empty_invisible_or_too_long_names_are_refused() -> None:
    entry = make_entry()
    for bad in (" !!! ", "\u200b", "\u0301", "x" * 501):
        with pytest.raises(services.InvalidName):
            add(entry.pk, bad)


@pytest.mark.django_db
def test_removing_the_primary_name_promotes_another() -> None:
    entry = make_entry()
    first = add(entry.pk, "Tên một")
    second = add(entry.pk, "Tên hai")
    services.remove_name(first.pk, mode=PRIVATE, now=T0)
    second.refresh_from_db()
    assert second.is_primary
    assert [n.pk for n in list_names(entry.pk, mode=PRIVATE)] == [second.pk]


@pytest.mark.django_db
def test_name_change_is_an_entry_write() -> None:
    entry = make_entry()
    old_rev = entry.rev
    add(entry.pk, "Tên một")
    entry.refresh_from_db()
    assert entry.rev != old_rev
    assert entry.updated_at == T0


@pytest.mark.django_db
def test_hidden_entry_names_are_untouchable_in_public_mode() -> None:
    hidden = make_entry(kind=PRIVATE_KIND)
    name = add(hidden.pk, "Bí mật CANARY-PRIVATE")
    with pytest.raises(EntryNotFound):
        add(hidden.pk, "Khác", mode=PUBLIC)
    with pytest.raises(EntryNotFound):
        services.remove_name(name.pk, mode=PUBLIC, now=T0)
    with pytest.raises(EntryNotFound):
        services.set_primary_name(name.pk, mode=PUBLIC, now=T0)
    with pytest.raises(EntryNotFound):
        list_names(hidden.pk, mode=PUBLIC)
    assert EntryName.objects.filter(pk=name.pk).exists()


@pytest.mark.django_db
def test_public_entry_names_are_listed_in_public_mode() -> None:
    entry = make_entry(kind=PUBLIC_KIND)
    add(entry.pk, "Công khai")
    assert [n.text for n in list_names(entry.pk, mode=PUBLIC)] == ["Công khai"]


@pytest.mark.django_db
def test_list_names_filters_by_visibility_when_entry_is_hidden_before_evaluation() -> None:
    entry = make_entry(kind=PUBLIC_KIND)
    add(entry.pk, "Tên công khai")

    names = list_names(entry.pk, mode=PUBLIC)
    Entry.objects.filter(pk=entry.pk).update(sensitivity_override=Sensitivity.PRIVATE)
    assert list(names) == []

    # Already hidden id still fails at the first read (404).
    with pytest.raises(EntryNotFound):
        list_names(entry.pk, mode=PUBLIC)

    # Trashing between the check and evaluation also yields no name.
    live = make_entry(kind=PUBLIC_KIND)
    add(live.pk, "Tên sắp vào thùng rác")
    live_names = list_names(live.pk, mode=PUBLIC)
    Entry.objects.filter(pk=live.pk).update(deleted_at=T0)
    assert list(live_names) == []


@pytest.mark.django_db
def test_an_entry_keeps_its_last_name() -> None:
    entry = make_entry()
    only = services.add_name(
        entry.pk, mode=PRIVATE, text="Tên duy nhất", language=NameLanguage.VI, primary=True, now=T0
    )
    with pytest.raises(services.LastNameRequired):
        services.remove_name(only.pk, mode=PRIVATE, now=T0)
    assert EntryName.objects.filter(entry=entry).count() == 1
