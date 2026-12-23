"""Platforms: the seed, and their management. They are never NSFW: every mode sees all."""

from uuid import UUID

import pytest

from apps.people import selectors, services
from apps.people.models import Platform
from apps.people.services import AccountIdentity, DuplicatePlatformName
from apps.people.tests.factories import PRIVATE, T0, make_account
from apps.vault.models import NameLanguage
from apps.vault.services import NewName
from shared.ids import new_id
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC
SEEDED = [
    "Bilibili", "Douyin", "Facebook", "Instagram", "Patreon", "Pixiv", "Pixiv Fanbox",
    "TikTok", "Weibo", "X", "Xiaohongshu", "YouTube",
]  # fmt: skip


@pytest.mark.django_db
def test_twelve_platforms_are_seeded_with_fixed_ids() -> None:
    seeded = Platform.objects.filter(seeded=True)
    assert sorted(p.name for p in seeded) == SEEDED
    # Fixed ids: both machines create the same rows, so sync sees one "TikTok".
    assert Platform.objects.get(name="TikTok").pk == UUID("01a21afd-4d77-7357-b526-cc329088ca3b")


@pytest.mark.django_db
def test_platforms_are_managed_without_the_pin() -> None:
    added = services.create_platform(name="  Threads ")
    assert (added.name, added.seeded) == ("Threads", False)
    with pytest.raises(DuplicatePlatformName):
        services.create_platform(name="threads")
    tiktok = Platform.objects.get(name="TikTok")
    renamed = services.rename_platform(tiktok.pk, mode=PUBLIC, name="TikTok VN")
    assert (renamed.name, renamed.seeded) == ("TikTok VN", True)
    with pytest.raises(selectors.PlatformNotFound):
        services.rename_platform(new_id(), mode=PUBLIC, name="Khác")


@pytest.mark.django_db
def test_every_mode_sees_every_platform_used_or_not() -> None:
    unused = services.create_platform(name="Threads")
    only_hidden = services.create_platform(name="Mastodon")
    make_account("Riêng CANARY-PRIVATE", platform=only_hidden, nsfw=True)
    for mode in (PUBLIC, PRIVATE):
        names = {p.name for p in selectors.list_platforms(mode=mode)}
        assert names == {*SEEDED, "Threads", "Mastodon"}
        assert selectors.get_platform(only_hidden.pk, mode=mode).pk == only_hidden.pk
    made = services.create_account(
        mode=PUBLIC, now=T0, names=[NewName("Mới", NameLanguage.VI)], platform_id=unused.pk,
        identity=AccountIdentity(handle="moi"),
    )  # fmt: skip
    assert made.platform_id == unused.pk
