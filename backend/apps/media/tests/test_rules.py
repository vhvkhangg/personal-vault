from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, errors, selectors, services
from apps.media.models import ContentType, Media
from apps.media.tests.factories import T0, picture_bytes, upload
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import Entry, SyncChange
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
pytestmark = pytest.mark.django_db


def add(entry: Entry, *files: SimpleUploadedFile) -> list[Media]:
    return services.add_media(entry.pk, mode=PRIVATE, files=files, now=T0)


def test_accepts_exactly_30_mib_and_leaves_entry_revision_unchanged(drive: Path) -> None:
    entry = make_fiction("Synthetic poster entry")
    base = entry.rev, entry.updated_at
    picture = picture_bytes().ljust(30 * 1024**2, b"\x00")
    [row] = add(entry, upload(data=picture))
    entry.refresh_from_db()
    assert row.size == 30 * 1024**2
    assert (entry.rev, entry.updated_at) == base
    assert row.is_primary


@pytest.mark.parametrize(("count", "error"), [(0, errors.NoPicture), (11, errors.TooManyFiles)])
def test_file_count_checked_before_opening_files(count: int, error: type[Exception]) -> None:
    entry = make_fiction("Synthetic file count entry")
    with pytest.raises(error):
        add(entry, *(upload(data=b"bad") for _ in range(count)))


def test_checks_request_size_at_boundary() -> None:
    services.check_upload_size(None)
    services.check_upload_size(200 * 1024**2)
    with pytest.raises(errors.UploadTooLarge):
        services.check_upload_size(200 * 1024**2 + 1)


def test_bad_file_in_batch_leaves_no_rows_outbox_or_files(drive: Path) -> None:
    entry = make_fiction("Synthetic three-file entry")
    initial = SyncChange.objects.count()
    oversized = picture_bytes().ljust(30 * 1024**2 + 1, b"\x00")
    with pytest.raises(errors.PictureTooBig) as caught:
        add(
            entry,
            upload(),
            upload("oversized.jpg", data=oversized),
            upload("last.jpg", data=b"bad"),
        )
    assert caught.value.file_name == "oversized.jpg"
    assert SyncChange.objects.count() == initial
    assert not Media.objects.exists()
    assert not drive.exists()


def test_duplicate_is_rejected_within_a_batch_and_on_the_same_entry(drive: Path) -> None:
    entry = make_fiction("Synthetic duplicate entry")
    other = make_fiction("Synthetic different entry")
    with pytest.raises(errors.DuplicatePicture) as batch:
        add(entry, upload(), upload("second.png"))
    assert batch.value.file_name == "second.png"
    assert not Media.objects.exists()
    add(entry, upload())
    with pytest.raises(errors.DuplicatePicture) as repeated:
        add(entry, upload("same.png"))
    assert repeated.value.file_name == "same.png"
    assert len(add(other, upload())) == 1


def test_duplicate_at_insert_uses_the_same_message_and_rolls_back_the_batch(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    entry = make_fiction("Synthetic concurrent upload entry")
    data = picture_bytes(color="blue")
    existing = Media(
        entry=entry, content_type=ContentType.PNG,
        size=len(data), width=24, height=18, sha256=sha256(data).hexdigest(), created_at=T0,
    )  # fmt: skip

    class FolderWithConcurrentUpload(adapters.MediaFolder):
        def write_new(self, rel: str, sealed: bytes) -> None:
            super().write_new(rel, sealed)
            if rel.endswith(".small.age") and existing._state.adding:
                vault.insert_record(existing)

    monkeypatch.setattr(adapters, "media_folder", lambda: FolderWithConcurrentUpload(drive))
    initial = SyncChange.objects.count()
    with pytest.raises(errors.DuplicatePicture) as caught:
        services.add_media(
            entry.pk, mode=PUBLIC, files=[upload(), upload("late.png", data=data)], now=T0
        )
    assert caught.value.file_name == "late.png"
    assert Media.objects.get(entry=entry).pk == existing.pk
    assert SyncChange.objects.count() == initial + 1  # the competing row only


def test_missing_hidden_and_trashed_entries_are_not_found() -> None:
    hidden = make_fiction("Synthetic CANARY-PRIVATE story", nsfw=True)
    trashed = make_fiction("Synthetic trashed story")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    for entry_id in (hidden.pk, trashed.pk, uuid4()):
        with pytest.raises(vault_reads.EntryNotFound):
            services.add_media(entry_id, mode=PUBLIC, files=[upload()], now=T0)


def test_main_image_selection_and_order(drive: Path) -> None:
    entry = make_fiction("Synthetic main picture entry")
    [first, second] = add(entry, upload(), upload("blue.png", data=picture_bytes(color="blue")))
    assert first.is_primary
    assert not second.is_primary
    [third] = add(entry, upload("green.png", data=picture_bytes(color="green")))
    assert not third.is_primary
    assert [row.pk for row in selectors.list_media(entry.pk, mode=PRIVATE)] == [
        first.pk,
        second.pk,
        third.pk,
    ]
    promoted = services.set_primary(second.pk, mode=PUBLIC, primary=True)
    assert promoted.is_primary
    first.refresh_from_db()
    assert not first.is_primary
    assert selectors.list_media(entry.pk, mode=PUBLIC)[0].pk == second.pk
    assert not services.set_primary(second.pk, mode=PUBLIC, primary=False).is_primary
    assert not any(row.is_primary for row in selectors.list_media(entry.pk, mode=PRIVATE))


def test_the_same_main_value_does_not_record(drive: Path) -> None:
    [image] = add(make_fiction("Synthetic image kept as main"), upload())
    changes = SyncChange.objects.count()
    assert services.set_primary(image.pk, mode=PRIVATE, primary=True).rev == image.rev
    assert SyncChange.objects.count() == changes
    assert services.set_primary(image.pk, mode=PRIVATE, primary=False).rev != image.rev


@pytest.mark.parametrize("rule", ["duplicate", "one_main"])
def test_database_constraints_protect_every_image_invariant(drive: Path, rule: str) -> None:
    entry = make_fiction("Synthetic constrained image")
    [first, second] = add(entry, upload(), upload(data=picture_bytes(color="blue")))
    updates: dict[str, dict[str, object]] = {
        "duplicate": {"sha256": first.sha256},
        "one_main": {"is_primary": True},
    }
    with pytest.raises(IntegrityError), transaction.atomic():
        Media.objects.filter(pk=second.pk).update(**updates[rule])


def test_caption_is_nfc_single_line_and_checked_after_cleanup(drive: Path) -> None:
    entry = make_fiction("Synthetic captioned entry")
    nfd = "  Ba\u0300n\r\nca\u0323nh   cu\u031b\u0309a\tso\u0302\u0309 \n "
    [row] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], caption=nfd, now=T0)
    assert row.caption == "Bàn cạnh cửa sổ"

    # 300 composed characters after NFC and whitespace collapse pass; 301 fail.
    at_limit = "  " + "a\u0300" * 150 + "\n\n  " + "b" * 149 + "  "
    assert len(services.clean_caption(at_limit)) == 300
    [exact] = services.add_media(
        entry.pk,
        mode=PRIVATE,
        files=[upload("second.png", data=picture_bytes(color="blue"))],
        caption=at_limit,
        now=T0,
    )
    assert len(exact.caption) == 300

    with pytest.raises(errors.CaptionTooLong) as caught:
        services.clean_caption("a" * 301)
    assert caught.value.public_message == "Chú thích dài quá 300 ký tự."

    for wrong in (None, 123, True, ["x"]):
        with pytest.raises(errors.InvalidMediaValue) as bad:
            services.clean_caption(wrong)
        assert isinstance(bad.value, vault_reads.VaultError)
        assert bad.value.public_message.endswith(".")


def test_add_media_applies_caption_to_whole_batch_and_writes_nothing_when_too_long(
    drive: Path,
) -> None:
    entry = make_fiction("Synthetic three-picture captioned entry")
    initial_changes = SyncChange.objects.count()

    with pytest.raises(errors.CaptionTooLong):
        services.add_media(
            entry.pk,
            mode=PRIVATE,
            files=[upload("bad.jpg", data=b"not-a-picture")],
            caption="a" * 301,
            now=T0,
        )
    assert not Media.objects.exists()
    assert not drive.exists()
    assert SyncChange.objects.count() == initial_changes

    files = [
        upload("1.png", data=picture_bytes(color="red")),
        upload("2.png", data=picture_bytes(color="blue")),
        upload("3.png", data=picture_bytes(color="green")),
    ]
    rows = services.add_media(
        entry.pk, mode=PRIVATE, files=files, caption="  Bàn\ncạnh  cửa sổ ", now=T0
    )
    assert [row.caption for row in rows] == ["Bàn cạnh cửa sổ"] * 3


def test_update_media_updates_given_keys_with_one_stamp_and_skips_noops(drive: Path) -> None:
    entry = make_fiction("Synthetic update_media entry")
    [first, second] = add(entry, upload(), upload("two.png", data=picture_bytes(color="blue")))

    # Only caption given: leaves is_primary alone.
    updated = services.update_media(
        second.pk, mode=PRIVATE, changes={"caption": "Bàn  cạnh\ncửa sổ"}
    )
    assert (updated.caption, updated.is_primary) == ("Bàn cạnh cửa sổ", False)

    # Only is_primary given: leaves caption alone.
    demoted = services.update_media(first.pk, mode=PRIVATE, changes={"is_primary": False})
    assert (demoted.caption, demoted.is_primary) == ("", False)

    # Same values (including whitespace/NFD equivalent and empty dict): no write, no outbox row.
    before_rev = updated.rev
    before_count = SyncChange.objects.count()
    for noop in (
        {},
        {"caption": "  Ba\u0300n cạnh cửa sổ  "},
        {"is_primary": False},
        {"is_primary": False, "caption": "Bàn cạnh cửa sổ"},
    ):
        same = services.update_media(second.pk, mode=PRIVATE, changes=noop)
        assert same.rev == before_rev
        assert SyncChange.objects.count() == before_count

    # Both keys change together: one transaction, one outbox row and one new rev for `second`.
    services.set_primary(first.pk, mode=PRIVATE, primary=True)
    second.refresh_from_db()
    old_rev = second.rev
    before_for_second = SyncChange.objects.filter(entity_id=second.pk).count()
    both = services.update_media(
        second.pk, mode=PRIVATE, changes={"is_primary": True, "caption": "Góc nắng chiều"}
    )
    first.refresh_from_db()
    assert (both.is_primary, both.caption, first.is_primary) == (True, "Góc nắng chiều", False)
    assert both.rev != old_rev
    assert SyncChange.objects.filter(entity_id=second.pk).count() == before_for_second + 1

    # Invalid values write nothing.
    count_now = SyncChange.objects.count()
    for bad_changes in (
        {"unknown": 1},
        {"is_primary": 1},
        {"is_primary": None},
        {"caption": None},
        {"caption": 123},
        {"caption": "x" * 301},
    ):
        with pytest.raises(errors.InvalidMediaValue):
            services.update_media(second.pk, mode=PRIVATE, changes=bad_changes)
    assert SyncChange.objects.count() == count_now


def test_update_media_hides_nsfw_trashed_and_unknown_ids(drive: Path) -> None:
    hidden_entry = make_fiction("Synthetic CANARY-PRIVATE media update", nsfw=True)
    normal_entry = make_fiction("Synthetic trashed media update")
    [hidden] = add(hidden_entry, upload())
    [trashed] = add(normal_entry, upload("t.png", data=picture_bytes(color="blue")))
    services.trash_media(trashed.pk, mode=PRIVATE, now=T0)

    for target in (hidden.pk, trashed.pk, uuid4()):
        with pytest.raises(errors.MediaNotFound):
            services.update_media(target, mode=PUBLIC, changes={"caption": "Thử"})
    hidden.refresh_from_db()
    assert hidden.caption == ""
