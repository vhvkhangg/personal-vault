"""Marking an entry NSFW, taking the mark off, and creating with it: only with the PIN,
and only for the kinds that can have it (docs/privacy.md → The rule)."""

from datetime import UTC, datetime
from itertools import product

import pytest

from apps.vault import services
from apps.vault.models import Entry, NameLanguage, SyncChange
from apps.vault.selectors import EntryNotFound
from apps.vault.tests.factories import MARKABLE_KIND, PLAIN_KIND, UNKNOWN_KIND, make_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.canary.testapp.models import CanaryNote

PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE
NOW = datetime(2026, 6, 1, tzinfo=UTC)
KINDS = (MARKABLE_KIND, PLAIN_KIND, UNKNOWN_KIND)


def changes_of(entry: Entry) -> int:
    return SyncChange.objects.filter(entity_id=entry.pk).count()


@pytest.mark.django_db
@pytest.mark.parametrize(("kind", "before", "after"), list(product(KINDS, *[(False, True)] * 2)))
def test_with_the_pin_every_kind_loses_the_mark_and_only_some_get_it(
    kind: str, before: bool, after: bool
) -> None:
    entry = make_entry(kind=kind, nsfw=before)
    refused = after and kind != MARKABLE_KIND
    if refused:
        with pytest.raises(services.KindCannotBeNsfw):
            services.set_nsfw(entry.pk, mode=PRIVATE, nsfw=after, now=NOW)
    else:
        assert services.set_nsfw(entry.pk, mode=PRIVATE, nsfw=after, now=NOW).nsfw is after
    stored = Entry.objects.get(pk=entry.pk)
    changed = not refused and before != after
    assert stored.nsfw is (after if changed else before)
    assert (stored.rev != entry.rev) is changed
    assert changes_of(entry) == int(changed)  # one change when it does, none when it does not


@pytest.mark.django_db
@pytest.mark.parametrize(("kind", "nsfw"), list(product(KINDS, (False, True))))
def test_without_the_pin_nobody_sets_or_clears_the_mark(kind: str, nsfw: bool) -> None:
    entry = make_entry(kind=kind)
    with pytest.raises(services.NsfwNeedsPin):
        services.set_nsfw(entry.pk, mode=PUBLIC, nsfw=nsfw, now=NOW)
    assert Entry.objects.get(pk=entry.pk).rev == entry.rev
    assert changes_of(entry) == 0


@pytest.mark.django_db
@pytest.mark.parametrize("nsfw", [False, True])
def test_a_hidden_id_is_not_found_before_anything_else(nsfw: bool) -> None:
    hidden = make_entry(nsfw=True)
    for entry_id in (hidden.pk, new_id()):
        with pytest.raises(EntryNotFound):
            services.set_nsfw(entry_id, mode=PUBLIC, nsfw=nsfw, now=NOW)
    assert Entry.objects.get(pk=hidden.pk).rev == hidden.rev


@pytest.mark.django_db
def test_creating_with_the_mark_needs_the_pin_and_writes_nothing() -> None:
    with pytest.raises(services.NsfwNeedsPin):
        services.create_named_entry(
            CanaryNote,
            mode=PUBLIC,
            now=NOW,
            names=[],  # the refusal comes before anything else is looked at
            nsfw=True,
            title="CANARY-PRIVATE",
        )
    assert not Entry.objects.exists()
    assert not SyncChange.objects.exists()


@pytest.mark.django_db
def test_creating_with_the_mark_needs_a_kind_that_can_have_it() -> None:
    from apps.knowledge.models import Note

    names = [services.NewName("CANARY-PRIVATE", NameLanguage.VI)]
    with pytest.raises(services.KindCannotBeNsfw):
        services.create_named_entry(
            Note, mode=PRIVATE, now=NOW, names=names, nsfw=True, body="CANARY-PRIVATE"
        )
    assert not Entry.objects.exists()
    entry_id = services.create_named_entry(
        CanaryNote, mode=PRIVATE, now=NOW, names=names, nsfw=True, title="CANARY-PRIVATE"
    )
    assert Entry.objects.get(pk=entry_id).nsfw is True


def test_the_refusals_say_what_to_do() -> None:
    assert services.NsfwNeedsPin.public_message == "Nhập PIN để thêm, đánh dấu hoặc bỏ dấu NSFW."
    assert (
        services.KindCannotBeNsfw.public_message
        == "Chỉ truyện, phim, người, tài khoản và bộ sưu tập đánh dấu NSFW được."
    )
    assert (
        services.LinkedToNsfw.public_message
        == "Ô này đang gắn với một mục NSFW. Nhập PIN rồi mở lại trang này để đổi."
    )
