import pytest

from apps.collection import selectors, services
from apps.collection.tests.factories import PRIVATE, PUBLIC, T0, make_collection
from apps.vault import services as vault
from apps.vault.models import NameLanguage, SyncChange
from apps.vault.selectors import EntryNotFound
from shared.privacy import Sensitivity
from shared.text import clean_multiline


def test_clean_multiline_normalizes_and_preserves_internal_breaks() -> None:
    assert clean_multiline("  Mo\u0302 tả\r\nDòng hai\rDòng ba \n") == "Mô tả\nDòng hai\nDòng ba"


@pytest.mark.django_db
def test_description_is_normalized_and_limited_after_cleaning() -> None:
    row = make_collection(description="  Mo\u0302 tả\r\nDòng hai\rDòng ba ")
    assert row.description == "Mô tả\nDòng hai\nDòng ba"
    for accepted in ("", "Đ" * 2_000):
        assert (
            services.update_collection(
                row.pk, mode=PRIVATE, now=T0, changes={"description": accepted}
            ).description
            == accepted
        )
    for invalid in ("x" * 2_001, None):
        with pytest.raises(services.InvalidCollection) as err:
            services.update_collection(
                row.pk, mode=PRIVATE, now=T0, changes={"description": invalid}
            )
        assert err.value.public_message == "Mô tả dài quá 2 000 ký tự."
    with pytest.raises(services.InvalidCollection):
        make_collection(description="x" * 2_001)


@pytest.mark.django_db
def test_create_needs_names() -> None:
    with pytest.raises(vault.InvalidName):
        services.create_collection(mode=PRIVATE, now=T0, names=[])


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("nsfw", "override", "error"),
    [
        (True, None, vault.PrivateRecordNeedsPrivateMode),
        (False, Sensitivity.PRIVATE, vault.PrivateRecordNeedsPrivateMode),
        (False, Sensitivity.PUBLIC, vault.PublicModeCanOnlyHide),
    ],
)
def test_public_create_refusals_leave_no_collection(
    nsfw: bool, override: Sensitivity | None, error: type[Exception]
) -> None:
    before = SyncChange.objects.count()
    with pytest.raises(error):
        services.create_collection(
            mode=PUBLIC,
            now=T0,
            names=[vault.NewName("Sưu tập thử", NameLanguage.VI)],
            nsfw=nsfw,
            sensitivity_override=override,
        )
    assert not selectors.list_collections(mode=PRIVATE).exists()
    assert SyncChange.objects.count() == before


@pytest.mark.django_db
def test_update_only_description_and_resend_keeps_rev() -> None:
    row = make_collection(description="Giới thiệu")
    before = SyncChange.objects.count()
    for changes in ({}, {"description": " Giới thiệu "}):
        assert (
            services.update_collection(row.pk, mode=PUBLIC, now=T0, changes=changes).rev == row.rev
        )
    assert SyncChange.objects.count() == before


@pytest.mark.django_db
def test_update_refuses_fields_other_than_description() -> None:
    row = make_collection(description="Giới thiệu")
    before = SyncChange.objects.count()
    with pytest.raises(services.InvalidCollectionChange) as error:
        services.update_collection(
            row.pk, mode=PRIVATE, now=T0, changes={"name": "Mới", "description": "Mô tả mới"}
        )
    assert error.value.public_message == "Bộ sưu tập chỉ đổi được mô tả."
    assert selectors.get_collection(row.pk, mode=PRIVATE).description == "Giới thiệu"
    assert SyncChange.objects.count() == before


@pytest.mark.django_db
def test_update_resolves_hidden_and_trashed_collections() -> None:
    hidden = make_collection("Tuyển tập CANARY-PRIVATE", nsfw=True)
    trashed = make_collection("Tuyển tập vào thùng rác")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    for row, mode in ((hidden, PUBLIC), (trashed, PRIVATE)):
        with pytest.raises(EntryNotFound):
            services.update_collection(row.pk, mode=mode, now=T0, changes={})
