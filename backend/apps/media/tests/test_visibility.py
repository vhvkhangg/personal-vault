from itertools import product
from pathlib import Path
from typing import cast

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.media import errors, selectors, services
from apps.media.tests.factories import T0, private_picture, upload
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(("nsfw", "trashed", "private"), list(product([False, True], repeat=3)))
def test_visibility_for_every_entry_and_picture_state(
    drive: Path, nsfw: bool, trashed: bool, private: bool
) -> None:
    entry = make_fiction("Synthetic CANARY-PRIVATE story" if nsfw else "Synthetic story", nsfw=nsfw)
    [image] = services.add_media(
        entry.pk, mode=PRIVATE, files=[upload(data=private_picture())], private=private, now=T0
    )
    if trashed:
        vault.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    for mode in (PUBLIC, PRIVATE, cast("PrivacyMode", "unknown")):
        entry_visible = not trashed and (mode is PRIVATE or not nsfw)
        image_visible = entry_visible and (mode is PRIVATE or not private)
        assert selectors.media_rows(mode=mode).filter(pk=image.pk).exists() == image_visible
        if entry_visible:
            assert [row.pk for row in selectors.list_media(entry.pk, mode=mode)] == (
                [image.pk] if image_visible else []
            )
        else:
            with pytest.raises(vault_reads.EntryNotFound):
                selectors.list_media(entry.pk, mode=mode)
        if image_visible:
            assert selectors.get_media(image.pk, mode=mode).pk == image.pk
        else:
            with pytest.raises(errors.MediaNotFound):
                selectors.get_media(image.pk, mode=mode)


def test_restore_recovers_main_image_and_purge_cascades_to_its_row(drive: Path) -> None:
    entry = make_fiction("Synthetic restored story")
    [image] = services.add_media(entry.pk, mode=PRIVATE, files=[upload()], private=False, now=T0)
    vault.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    with pytest.raises(errors.MediaNotFound):
        selectors.get_media(image.pk, mode=PRIVATE)
    vault.restore_entry(entry.pk, mode=PRIVATE, now=T0)
    assert selectors.get_media(image.pk, mode=PUBLIC).is_primary
    vault.trash_entry(entry.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(entry.pk, mode=PRIVATE)
    assert not type(image).objects.filter(pk=image.pk).exists()
