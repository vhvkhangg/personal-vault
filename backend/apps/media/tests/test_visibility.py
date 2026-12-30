from itertools import product
from pathlib import Path
from typing import cast

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.media import errors, selectors, services
from apps.media.tests.factories import T0, picture_bytes, private_picture, upload
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(("nsfw", "trashed"), list(product([False, True], repeat=2)))
def test_a_picture_shows_exactly_when_its_entry_does(
    drive: Path, nsfw: bool, trashed: bool
) -> None:
    entry = make_fiction("Synthetic CANARY-PRIVATE story" if nsfw else "Synthetic story", nsfw=nsfw)
    data = private_picture() if nsfw else picture_bytes()
    [image] = services.add_media(entry.pk, mode=PRIVATE, files=[upload(data=data)], now=T0)
    if trashed:
        vault.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    for mode in (PUBLIC, PRIVATE, cast("PrivacyMode", "unknown")):
        shown = not trashed and (mode is PRIVATE or not nsfw)
        assert selectors.media_rows(mode=mode).filter(pk=image.pk).exists() == shown
        if shown:
            assert [row.pk for row in selectors.list_media(entry.pk, mode=mode)] == [image.pk]
            assert selectors.get_media(image.pk, mode=mode).pk == image.pk
            assert services.read_picture(image.pk, mode=mode, small=False).data == data
        else:
            with pytest.raises(vault_reads.EntryNotFound):
                selectors.list_media(entry.pk, mode=mode)
            with pytest.raises(errors.MediaNotFound):
                selectors.get_media(image.pk, mode=mode)
            for small in (False, True):
                with pytest.raises(errors.MediaNotFound):
                    services.read_picture(image.pk, mode=mode, small=small)


def test_the_main_picture_of_an_nsfw_story_is_in_a_list_only_with_the_pin(drive: Path) -> None:
    normal = make_fiction("Synthetic story")
    hidden = make_fiction("Synthetic CANARY-PRIVATE story", nsfw=True)
    for entry, data in ((normal, picture_bytes()), (hidden, private_picture())):
        services.add_media(entry.pk, mode=PRIVATE, files=[upload(data=data)], now=T0)
    ids = [normal.pk, hidden.pk]
    assert set(services.main_pictures(ids, mode=PUBLIC)) == {normal.pk}
    assert set(services.main_pictures(ids, mode=cast("PrivacyMode", "unknown"))) == {normal.pk}
    shown = services.main_pictures(ids, mode=PRIVATE)
    assert set(shown) == set(ids)
    main = selectors.main_image(hidden.pk, mode=PRIVATE)
    assert main is not None
    assert f'src="/api/nsfw/media/{main.pk}/small"' in shown[hidden.pk]


def test_marking_an_entry_hides_its_pictures_and_unmarking_shows_them(drive: Path) -> None:
    entry = make_fiction("Synthetic CANARY-PRIVATE story marked later")
    [image] = services.add_media(
        entry.pk, mode=PRIVATE, files=[upload(data=private_picture())], now=T0
    )
    assert selectors.get_media(image.pk, mode=PUBLIC).is_primary
    vault.set_nsfw(entry.pk, mode=PRIVATE, nsfw=True, now=T0)
    with pytest.raises(errors.MediaNotFound):
        selectors.get_media(image.pk, mode=PUBLIC)
    vault.set_nsfw(entry.pk, mode=PRIVATE, nsfw=False, now=T0)
    shown = selectors.get_media(image.pk, mode=PUBLIC)
    assert (shown.is_primary, shown.rev) == (True, image.rev)  # the picture itself is untouched


def test_restore_recovers_main_image_and_purge_cascades_to_its_row(drive: Path) -> None:
    entry = make_fiction("Synthetic restored story")
    [image] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], now=T0)
    vault.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    with pytest.raises(errors.MediaNotFound):
        selectors.get_media(image.pk, mode=PRIVATE)
    vault.restore_entry(entry.pk, mode=PRIVATE, now=T0)
    assert selectors.get_media(image.pk, mode=PUBLIC).is_primary
    vault.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(entry.pk, mode=PRIVATE)
    assert not type(image).objects.filter(pk=image.pk).exists()
