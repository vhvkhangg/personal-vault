"""Platforms: the seed, management in PRIVATE mode, which ones PUBLIC mode sees."""

from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.people import selectors, services
from apps.people.models import Platform
from apps.people.services import AccountIdentity, DuplicatePlatformName, PlatformsNeedPrivateMode
from apps.people.tests.factories import PRIVATE, T0, make_account
from apps.vault import services as vault
from apps.vault.models import Entry, NameLanguage
from apps.vault.services import NewName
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
    services.create_account(
        mode=PUBLIC, now=T0, names=[NewName("Mới", NameLanguage.VI)], platform_id=platform.pk,
        identity=AccountIdentity(handle="moi"),
    )  # fmt: skip


# --- property: PUBLIC mode sees the seeded platforms and those of PUBLIC live accounts --

account_specs = st.lists(
    st.tuples(
        st.booleans(),  # on the added platform (else TikTok)
        st.booleans(),  # nsfw
        st.sampled_from([None, Sensitivity.PRIVATE]),
        st.booleans(),  # trashed
    ),
    max_size=5,
)


@pytest.mark.django_db
@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=account_specs)
def test_public_platforms_are_exactly_the_expected_ones(
    specs: list[tuple[bool, bool, Sensitivity | None, bool]],
) -> None:
    Entry.objects.all().delete()
    Platform.objects.filter(seeded=False).delete()
    added = services.create_platform(mode=PRIVATE, name="Nền tảng CANARY-PRIVATE")
    shown = False
    for number, (on_added, nsfw, override, trashed) in enumerate(specs):
        platform = added if on_added else Platform.objects.get(name="TikTok")
        account = make_account(
            f"Kênh {number} CANARY-PRIVATE", platform=platform, handle=f"k{number}",
            nsfw=nsfw, override=override,
        )  # fmt: skip
        if trashed:
            vault.trash_entry(account.pk, mode=PRIVATE, now=T0)
        shown |= on_added and not (nsfw or override)  # in the trash too: PUBLIC sees it there
    names = {p.name for p in selectors.list_platforms(mode=PUBLIC)}
    assert names == set(SEEDED) | ({added.name} if shown else set())
