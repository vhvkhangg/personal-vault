from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import IntegrityError, transaction

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, errors, selectors, services
from apps.media.models import ContentType, Media
from apps.media.tests.factories import T0, picture_bytes, private_picture, upload
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import Entry, SyncChange
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
pytestmark = pytest.mark.django_db


def add(entry: Entry, *files: SimpleUploadedFile, private: bool = False) -> list[Media]:
    return services.add_media(entry.pk, mode=PRIVATE, files=files, private=private, now=T0)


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


@pytest.mark.parametrize(
    ("private", "expected"),
    [(False, errors.DuplicatePicture.public_message), (True, vault_reads.PRIVATE_EXACT_MESSAGE)],
)
def test_duplicate_at_insert_uses_the_same_message_and_rolls_back_the_batch(
    drive: Path, monkeypatch: pytest.MonkeyPatch, private: bool, expected: str
) -> None:
    entry = make_fiction("Synthetic concurrent upload entry")
    [seed] = add(make_fiction("Synthetic earlier picture set up in private mode"), upload())
    data = private_picture() if private else picture_bytes(color="blue")
    existing = Media(
        entry=entry, is_private=private, key=seed.key, content_type=ContentType.PNG,
        size=len(data), width=24, height=18, sha256=sha256(data).hexdigest(), created_at=T0,
    )  # fmt: skip

    class FolderWithConcurrentUpload(adapters.MediaFolder):
        def write_new(self, rel: str, sealed: bytes) -> None:
            super().write_new(rel, sealed)
            if rel.endswith(".small.age") and existing._state.adding:
                vault.insert_record(existing)

    monkeypatch.setattr(adapters, "media_folder", lambda: FolderWithConcurrentUpload(drive))
    initial = SyncChange.objects.count()
    with pytest.raises(errors.FileError) as caught:
        services.add_media(
            entry.pk,
            mode=PUBLIC,
            files=[upload(), upload("late.png", data=data)],
            private=False,
            now=T0,
        )
    assert caught.value.public_message == expected
    assert caught.value.file_name == "late.png"
    assert Media.objects.get(entry=entry).pk == existing.pk
    assert SyncChange.objects.count() == initial + 1  # the competing row only


def test_missing_hidden_and_trashed_entries_are_not_found() -> None:
    hidden = make_fiction("Synthetic CANARY-PRIVATE story", nsfw=True)
    trashed = make_fiction("Synthetic trashed story")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    for entry_id in (hidden.pk, trashed.pk, uuid4()):
        with pytest.raises(vault_reads.EntryNotFound):
            services.add_media(entry_id, mode=PUBLIC, files=[upload()], private=False, now=T0)


def test_main_image_selection_and_order(drive: Path) -> None:
    entry = make_fiction("Synthetic main picture entry")
    [hidden] = add(entry, upload(data=private_picture()), private=True)
    assert not hidden.is_primary
    [first, second] = add(entry, upload(), upload("blue.png", data=picture_bytes(color="blue")))
    assert first.is_primary
    assert not second.is_primary
    [third] = add(entry, upload("green.png", data=picture_bytes(color="green")))
    assert not third.is_primary
    assert [row.pk for row in selectors.list_media(entry.pk, mode=PRIVATE)] == [
        first.pk,
        hidden.pk,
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


def test_hiding_main_drops_primary_and_same_value_does_not_record(drive: Path) -> None:
    entry = make_fiction("Synthetic image to hide")
    [image] = add(entry, upload(data=private_picture()))
    same_primary = services.set_primary(image.pk, mode=PRIVATE, primary=True)
    same_privacy = services.set_private(image.pk, mode=PRIVATE, private=False)
    assert same_primary.rev == same_privacy.rev == image.rev
    hidden = services.set_private(image.pk, mode=PUBLIC, private=True)
    assert hidden.is_private
    assert not hidden.is_primary
    assert hidden.rev != image.rev
    with pytest.raises(errors.MediaNotFound):
        services.set_private(image.pk, mode=PUBLIC, private=False)
    with pytest.raises(errors.PrivateNotPrimary):
        services.set_primary(image.pk, mode=PRIVATE, primary=True)
    assert not services.set_private(image.pk, mode=PRIVATE, private=False).is_private


@pytest.mark.parametrize("rule", ["duplicate", "one_main", "private_not_main"])
def test_database_constraints_protect_every_image_invariant(drive: Path, rule: str) -> None:
    entry = make_fiction("Synthetic constrained image")
    [first, second] = add(entry, upload(), upload(data=private_picture()))
    updates: dict[str, dict[str, object]] = {
        "duplicate": {"sha256": first.sha256},
        "one_main": {"is_primary": True},
        "private_not_main": {"is_primary": True, "is_private": True},
    }
    target = first if rule == "private_not_main" else second
    with pytest.raises(IntegrityError), transaction.atomic():
        Media.objects.filter(pk=target.pk).update(**updates[rule])


def test_unhide_refused_while_hide_waits_and_allowed_afterwards(drive: Path) -> None:
    from apps.sync.models import ReceivedBundle

    assert (
        errors.MediaUnhideWaitsForHide.public_message
        == "Ảnh này đang chờ lệnh ẩn từ máy kia: đồng bộ xong rồi thử lại."
    )
    entry = make_fiction("Synthetic waiting hide image entry")
    [image] = add(entry, upload(data=private_picture()))
    services.set_private(image.pk, mode=PRIVATE, private=True)
    image.refresh_from_db()
    waiting = ReceivedBundle.objects.create(
        machine="desktop",
        sequence=1,
        received_at=T0,
        pending_hides={f"media.media:{image.pk}": False},
    )
    before_rev = image.rev
    before_changes = SyncChange.objects.count()

    with pytest.raises(errors.MediaUnhideWaitsForHide):
        services.set_private(image.pk, mode=PRIVATE, private=False)
    with pytest.raises(errors.MediaUnhideWaitsForHide):
        services.change_media(image.pk, mode=PRIVATE, primary=True, private=False)

    image.refresh_from_db()
    assert (image.is_private, image.is_primary, image.rev) == (True, False, before_rev)
    assert SyncChange.objects.count() == before_changes
    # Keeping it private is still allowed (no-op).
    assert services.set_private(image.pk, mode=PRIVATE, private=True).is_private

    # Once the waiting bundle applies, un-hiding is allowed.
    ReceivedBundle.objects.filter(pk=waiting.pk).update(applied_at=T0, pending_hides={})
    shown = services.set_private(image.pk, mode=PRIVATE, private=False)
    assert not shown.is_private
