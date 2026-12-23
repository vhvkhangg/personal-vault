"""Accounts: identity, the clash answer, the person link (docs/modules/people.md → Slice 2)."""

from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.people import selectors, services
from apps.people.models import Account, PersonRole, Platform
from apps.people.services import (
    AccountExists,
    AccountIdentity,
    HiddenAccountExists,
    InvalidAccountValue,
)
from apps.people.tests.factories import PRIVATE, T0, make_account, make_person, tiktok
from apps.vault import services as vault
from apps.vault.models import Entry, NameLanguage, Tag
from apps.vault.selectors import NSFW_EXACT_MESSAGE, EntryNotFound, search_module, visible
from apps.vault.services import NewName
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC


def create(mode: PrivacyMode = PUBLIC, **identity: str | None) -> Account:
    return services.create_account(
        mode=mode, now=T0, names=[NewName("Tài khoản", NameLanguage.VI)],
        platform_id=tiktok().pk, identity=AccountIdentity(**identity),  # type: ignore[arg-type]
    )  # fmt: skip


@pytest.mark.django_db
def test_create_keeps_the_fields_and_cleans_the_handle() -> None:
    idol = make_person("Idol", role=PersonRole.PUBLIC_FIGURE)
    account = make_account(
        "Kênh thử", handle="  @Kenh_Thu ", external_id=" 12345 ",
        url="https://www.tiktok.com/@kenh_thu", person=idol, note=" Hay đăng nhảy ",
    )  # fmt: skip
    account.refresh_from_db()
    assert account.kind == Account.entry_kind()
    assert (account.handle, account.external_id) == ("Kenh_Thu", "12345")
    assert (account.url, account.holder_id, account.note) == (
        "https://www.tiktok.com/@kenh_thu", idol.pk, "Hay đăng nhảy",
    )  # fmt: skip


@pytest.mark.parametrize(
    "identity",
    [
        {"handle": "", "external_id": None, "url": ""},  # none of the three
        {"handle": "@", "external_id": "  ", "url": ""},  # blank after cleaning
        {"handle": "", "url": "ftp://example.com/x"},
        {"handle": "", "url": "javascript:alert(1)"},
        {"handle": "x" * 101},
        {"handle": "", "external_id": "1" * 101},
    ],
)
@pytest.mark.django_db
def test_identity_rules_are_checked(identity: dict[str, str | None]) -> None:
    with pytest.raises(InvalidAccountValue):
        create(PRIVATE, **identity)
    assert not Account.objects.exists()


@pytest.mark.django_db
def test_one_account_per_platform_and_id() -> None:
    make_account(external_id="ABC")
    with pytest.raises(AccountExists):
        create(PRIVATE, handle="khac", external_id="abc")  # compared case-insensitively
    other = Platform.objects.get(name="Douyin")
    services.create_account(
        mode=PRIVATE, now=T0, names=[NewName("Khác", NameLanguage.VI)], platform_id=other.pk,
        identity=AccountIdentity(external_id="ABC"),
    )  # fmt: skip
    make_account("Cùng handle")  # the same handle twice only warns (slice 4)
    assert Account.objects.count() == 3


@pytest.mark.django_db
def test_a_clash_with_a_hidden_account_says_only_the_fixed_text() -> None:
    make_account("Riêng CANARY-PRIVATE", external_id="999", nsfw=True)
    with pytest.raises(HiddenAccountExists) as raised:
        create(PUBLIC, handle="moi", external_id="999")
    assert raised.value.public_message == NSFW_EXACT_MESSAGE
    with pytest.raises(AccountExists):  # PRIVATE mode sees it, so the plain answer
        create(PRIVATE, handle="moi", external_id="999")
    assert not issubclass(HiddenAccountExists, AccountExists)


@pytest.mark.django_db
def test_update_changes_only_the_keys_given() -> None:
    account = make_account(external_id="1")
    make_account("Khác", external_id="2")
    changed = services.update_account(
        account.pk, mode=PRIVATE, now=T0, changes={"handle": "@moi", "note": "Mới"}
    )
    assert (changed.handle, changed.note, changed.external_id) == ("moi", "Mới", "1")
    rev = changed.rev
    services.update_account(account.pk, mode=PRIVATE, now=T0, changes={"handle": "moi"})
    assert Account.objects.get(pk=account.pk).rev == rev  # nothing changed, nothing written
    with pytest.raises(AccountExists):
        services.update_account(account.pk, mode=PRIVATE, now=T0, changes={"external_id": "2"})
    with pytest.raises(InvalidAccountValue):  # it would have no identity left
        services.update_account(
            account.pk, mode=PRIVATE, now=T0, changes={"handle": "", "external_id": None}
        )
    with pytest.raises(InvalidAccountValue):
        services.update_account(account.pk, mode=PRIVATE, now=T0, changes={"nsfw": True})


@pytest.mark.django_db
def test_a_trashed_account_cannot_be_read_or_changed() -> None:
    account = make_account()
    vault.trash_entry(account.pk, mode=PRIVATE, now=T0)
    with pytest.raises(EntryNotFound):
        selectors.get_account(account.pk, mode=PRIVATE)
    with pytest.raises(EntryNotFound):
        services.update_account(account.pk, mode=PRIVATE, now=T0, changes={"note": "x"})


@pytest.mark.django_db
def test_list_filters() -> None:
    idol = make_person("Idol", role=PersonRole.PUBLIC_FIGURE)
    douyin = Platform.objects.get(name="Douyin")
    first = make_account("Một", person=idol)
    second = make_account("Hai", platform=douyin)
    he = Tag.objects.get(name="HE")
    vault.tag_entry(second.pk, he.pk, mode=PRIVATE, now=T0)

    def ids(**filters: object) -> list[UUID]:
        return [a.pk for a in selectors.list_accounts(mode=PRIVATE, **filters)]  # type: ignore[arg-type]

    assert set(ids()) == {first.pk, second.pk}
    assert ids(platform_id=douyin.pk) == [second.pk]
    assert ids(person_id=idol.pk) == [first.pk]
    assert ids(tag_ids=[he.pk]) == [second.pk]
    assert [a.pk for a in selectors.list_person_accounts(idol.pk, mode=PRIVATE)] == [first.pk]


@pytest.mark.django_db
def test_search_finds_an_account_by_handle_id_and_note() -> None:
    account = make_account(handle="kenh_dac_biet", external_id="778899", note="Vẽ phong cảnh")
    for text in ("kenh_dac_biet", "778899", "phong cảnh"):
        page = search_module(text, mode=PUBLIC, module="people", tag_ids=[], limit=10)
        assert [e.pk for e in page.items] == [account.pk], text


@pytest.mark.django_db
def test_an_acquaintance_shows_on_the_account_without_the_pin() -> None:
    friend = make_person("Bạn", role=PersonRole.ACQUAINTANCE)
    account = make_account("Kênh của bạn", person=friend)
    shown = selectors.get_account(account.pk, mode=PUBLIC)
    assert getattr(shown, selectors.ACCOUNT_PERSON) == friend.pk
    assert getattr(shown, selectors.ACCOUNT_PERSON_NAME) == "Bạn"
    assert [a.pk for a in selectors.list_person_accounts(friend.pk, mode=PUBLIC)] == [account.pk]


@pytest.mark.django_db
def test_the_person_shows_only_when_visible() -> None:
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE, nsfw=True)
    account = make_account("Kênh của bạn", person=friend)
    public = selectors.get_account(account.pk, mode=PUBLIC)
    private = selectors.get_account(account.pk, mode=PRIVATE)
    assert getattr(public, selectors.ACCOUNT_PERSON) is None
    assert getattr(private, selectors.ACCOUNT_PERSON) == friend.pk
    assert getattr(private, selectors.ACCOUNT_PERSON_NAME) == "Bạn CANARY-PRIVATE"
    assert list(selectors.list_accounts(mode=PUBLIC, person_id=friend.pk)) == []
    with pytest.raises(EntryNotFound):
        selectors.list_person_accounts(friend.pk, mode=PUBLIC)
    with pytest.raises(EntryNotFound):  # nor can PUBLIC mode link to a hidden person
        services.update_account(account.pk, mode=PUBLIC, now=T0, changes={"person": friend.pk})


@pytest.mark.django_db
def test_purging_the_person_keeps_the_account() -> None:
    idol = make_person("Idol", role=PersonRole.PUBLIC_FIGURE)
    account = make_account(person=idol)
    vault.trash_entry(idol.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(idol.pk, mode=PRIVATE)
    account.refresh_from_db()
    assert account.holder_id is None


@pytest.mark.django_db
def test_an_nsfw_account_needs_the_pin_whether_or_not_one_is_hidden_there() -> None:
    make_account("Riêng CANARY-PRIVATE", handle="co_san", external_id="999", nsfw=True)
    for external_id in ("999", "1000"):  # the same answer: it is given before the clash check
        with pytest.raises(vault.NsfwNeedsPin):
            services.create_account(
                mode=PUBLIC, now=T0, names=[NewName("Riêng", NameLanguage.VI)],
                platform_id=tiktok().pk, nsfw=True,
                identity=AccountIdentity(handle="rieng", external_id=external_id),
            )  # fmt: skip
    assert Account.objects.count() == 1


# --- property: shown unless the owner marks it NSFW ------------------------------------


@pytest.mark.django_db
@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(marks=st.lists(st.booleans(), max_size=6))
def test_public_accounts_are_exactly_the_expected_ones(marks: list[bool]) -> None:
    Entry.objects.all().delete()
    expected = set()
    for number, nsfw in enumerate(marks):
        name = f"Kênh {number} CANARY-PRIVATE" if nsfw else f"Kênh {number}"
        account = make_account(name, handle=f"kenh_{number}", nsfw=nsfw)
        if not nsfw:
            expected.add(account.pk)
    assert {a.pk for a in selectors.list_accounts(mode=PUBLIC)} == expected


@pytest.mark.django_db
def test_public_mode_never_touches_a_hidden_person_link() -> None:
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE, nsfw=True)
    idol = make_person("Idol", role=PersonRole.PUBLIC_FIGURE)
    linked = make_account("Kênh có người ẩn", handle="co_nguoi", person=friend)
    before = Account.objects.get(pk=linked.pk)
    # What PUBLIC mode shows (no person) sent back: nothing changes, nothing is written.
    services.update_account(linked.pk, mode=PUBLIC, now=T0, changes={"person": None})
    with pytest.raises(vault.LinkedToNsfw) as refused:
        services.update_account(linked.pk, mode=PUBLIC, now=T0, changes={"person": idol.pk})
    text = "Ô này đang gắn với một mục NSFW. Nhập PIN rồi mở lại trang này để đổi."
    assert refused.value.public_message == text
    vault.trash_entry(friend.pk, mode=PRIVATE, now=T0)  # still NSFW in the trash
    with pytest.raises(vault.LinkedToNsfw):
        services.update_account(linked.pk, mode=PUBLIC, now=T0, changes={"person": idol.pk})
    after = Account.objects.get(pk=linked.pk)
    assert (after.holder_id, after.rev, after.updated_at) == (
        friend.pk, before.rev, before.updated_at,
    )  # fmt: skip
    changed = services.update_account(linked.pk, mode=PRIVATE, now=T0, changes={"person": idol.pk})
    assert changed.holder_id == idol.pk


@pytest.mark.django_db
def test_the_holder_changes_without_the_pin_from_none_and_from_a_normal_person() -> None:
    first, second = make_person("Người A"), make_person("Người B")
    hidden = make_person("Bạn CANARY-PRIVATE", nsfw=True)
    account = make_account()
    for wanted in (first.pk, second.pk, None, second.pk):
        services.update_account(account.pk, mode=PUBLIC, now=T0, changes={"person": wanted})
        assert Account.objects.get(pk=account.pk).holder_id == wanted
    with pytest.raises(EntryNotFound):  # a hidden person is no choice
        services.update_account(account.pk, mode=PUBLIC, now=T0, changes={"person": hidden.pk})


@pytest.mark.django_db
def test_a_clash_with_a_visible_account_in_the_trash_says_it_exists() -> None:
    gone = make_account(external_id="555")
    vault.trash_entry(gone.pk, mode=PRIVATE, now=T0)
    with pytest.raises(AccountExists):
        create(PUBLIC, handle="moi", external_id="555")


# --- property: the person shows exactly when both the account and the person do -------

holder_specs = st.tuples(
    st.booleans(),  # account nsfw
    st.sampled_from([PersonRole.CREATOR, PersonRole.ACQUAINTANCE]),
    st.booleans(),  # person nsfw
    st.booleans(),  # person trashed
)


@pytest.mark.django_db
@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=st.lists(holder_specs, max_size=4))
def test_the_person_shows_exactly_when_both_are_visible(
    specs: list[tuple[bool, PersonRole, bool, bool]],
) -> None:
    Entry.objects.all().delete()
    made = []
    for number, (nsfw, role, person_nsfw, trashed) in enumerate(specs):
        person = make_person(f"Người {number} CANARY-PRIVATE", role=role, nsfw=person_nsfw)
        name = f"Kênh {number} CANARY-PRIVATE"
        account = make_account(name, handle=f"kenh_{number}", nsfw=nsfw, person=person)
        if trashed:
            vault.trash_entry(person.pk, mode=PRIVATE, now=T0)
        made.append((account, person, trashed))
    for mode in (PUBLIC, PRIVATE):
        seen = set(visible(Entry.objects.all(), mode=mode).values_list("pk", flat=True))
        shown = {
            a.pk: getattr(a, selectors.ACCOUNT_PERSON) for a in selectors.list_accounts(mode=mode)
        }
        for account, person, _trashed in made:
            if account.pk not in seen:
                assert account.pk not in shown
                continue
            assert shown[account.pk] == (person.pk if person.pk in seen else None)


@pytest.mark.django_db
def test_a_link_python_cannot_read_is_refused() -> None:
    with pytest.raises(InvalidAccountValue):
        create(PRIVATE, handle="", url="https://weibo.com\uff0fu\uff0fkenh")
