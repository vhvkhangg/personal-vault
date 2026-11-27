"""Platforms: the seed, management in PRIVATE mode, which ones PUBLIC mode sees."""

from uuid import UUID

import pytest

from apps.people import selectors, services
from apps.people.models import Platform
from apps.people.services import DuplicatePlatformName, PlatformsNeedPrivateMode
from apps.people.tests.factories import PRIVATE, make_account
from shared.privacy import PrivacyMode, Sensitivity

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
def test_platforms_are_managed_in_private_mode_only() -> None:
    added = services.create_platform(mode=PRIVATE, name="  Threads ")
    assert (added.name, added.seeded) == ("Threads", False)
    with pytest.raises(DuplicatePlatformName):
        services.create_platform(mode=PRIVATE, name="threads")
    with pytest.raises(PlatformsNeedPrivateMode):
        services.create_platform(mode=PUBLIC, name="Khác")
    with pytest.raises(PlatformsNeedPrivateMode):
        services.rename_platform(added.pk, mode=PUBLIC, name="Threads 2")
    tiktok = Platform.objects.get(name="TikTok")
    renamed = services.rename_platform(tiktok.pk, mode=PRIVATE, name="TikTok VN")
    assert (renamed.name, renamed.seeded) == ("TikTok VN", True)


@pytest.mark.django_db
def test_an_added_platform_shows_in_public_mode_only_with_a_public_account() -> None:
    secret = services.create_platform(mode=PRIVATE, name="Nền tảng CANARY-PRIVATE")

    def public_names() -> set[str]:
        return {p.name for p in selectors.list_platforms(mode=PUBLIC)}

    assert set(SEEDED) == public_names()
    make_account("Riêng CANARY-PRIVATE", platform=secret, override=Sensitivity.PRIVATE)
    assert secret.name not in public_names()
    with pytest.raises(selectors.PlatformNotFound):
        selectors.get_platform(secret.pk, mode=PUBLIC)
    make_account("Công khai", platform=secret, handle="cong_khai")
    assert secret.name in public_names()
    assert len(selectors.list_platforms(mode=PRIVATE)) == 13


@pytest.mark.django_db
def test_public_mode_cannot_use_a_hidden_platform() -> None:
    secret = services.create_platform(mode=PRIVATE, name="Ẩn")
    with pytest.raises(selectors.PlatformNotFound):
        make_account_public(secret)


def make_account_public(platform: Platform) -> None:
    from apps.people.services import AccountIdentity
    from apps.people.tests.factories import T0
    from apps.vault.models import NameLanguage
    from apps.vault.services import NewName

    services.create_account(
        mode=PUBLIC, now=T0, names=[NewName("Mới", NameLanguage.VI)], platform_id=platform.pk,
        identity=AccountIdentity(handle="moi"),
    )  # fmt: skip
