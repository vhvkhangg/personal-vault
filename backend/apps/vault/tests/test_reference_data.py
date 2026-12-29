"""Countries, languages and currencies (docs/modules/vault.md → Slice 8)."""

import json
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command

from apps.vault import reference_loader, services
from apps.vault.models import Country, Currency, Language
from apps.vault.selectors import (
    REFERENCE_MODELS,
    ReferenceList,
    ReferenceNotFound,
    get_reference_by_code,
    list_reference,
)
from shared.privacy import PrivacyMode

DATA = json.loads(
    (Path(__file__).resolve().parents[1] / "reference_data.json").read_text(encoding="utf-8")
)
PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_the_migration_loads_every_row_with_the_fixed_ids() -> None:
    for model, table in ((Country, "countries"), (Language, "languages"), (Currency, "currencies")):
        expected = {(row["id"], row["code"]) for row in DATA[table]}
        assert {(str(pk), code) for pk, code in model.objects.values_list("pk", "code")} == expected


@pytest.mark.django_db
def test_loading_again_changes_nothing_and_keeps_the_owner_edits() -> None:
    vietnam = Country.objects.get(code="VN")
    services.rename_reference(
        ReferenceList.COUNTRY, vietnam.pk, mode=PRIVATE, name_vi="Việt Nam ta", name_en="Vietnam"
    )
    services.set_reference_common(
        ReferenceList.CURRENCY, Currency.objects.get(code="EUR").pk, mode=PRIVATE, common=False
    )
    counts = (Country.objects.count(), Language.objects.count(), Currency.objects.count())
    services.load_reference_data()
    assert (Country.objects.count(), Language.objects.count(), Currency.objects.count()) == counts
    assert Country.objects.get(code="VN").name_vi == "Việt Nam ta"
    assert Currency.objects.get(code="EUR").common is False


@pytest.mark.django_db
def test_a_missing_row_comes_back_with_its_id() -> None:
    thai = Language.objects.get(code="th")
    thai_id = thai.pk
    thai.delete()
    output = StringIO()
    call_command("load_reference_data", stdout=output)
    assert output.getvalue() == "Đã nạp dữ liệu tham chiếu.\n"
    assert Language.objects.get(code="th").pk == thai_id


@pytest.mark.django_db
def test_currencies_know_their_decimal_places() -> None:
    # ISO 4217 minor units (where CLDR's display digits differ: IQD, RSD).
    places = dict(Currency.objects.values_list("code", "minor_units"))
    assert (places["VND"], places["USD"], places["JPY"], places["KWD"]) == (0, 2, 0, 3)
    assert (places["IQD"], places["RSD"]) == (3, 2)
    assert "BGN" not in places  # withdrawn from ISO 4217 (Bulgaria uses EUR)
    assert Currency.objects.get(code="VND").symbol == "₫"


@pytest.mark.django_db
def test_codes_are_written_as_the_standards_write_them() -> None:
    assert all(
        code.isupper() and len(code) == 2 for code in Country.objects.values_list("code", flat=True)
    )
    assert all(
        code.isupper() and len(code) == 3
        for code in Country.objects.values_list("alpha3", flat=True)
    )
    assert all(code.islower() for code in Language.objects.values_list("code", flat=True))
    assert all(
        code.isupper() and len(code) == 3
        for code in Currency.objects.values_list("code", flat=True)
    )


@pytest.mark.django_db
def test_lists_put_common_rows_first_then_vietnamese_order() -> None:
    names = [row.name_vi for row in list_reference(ReferenceList.COUNTRY, mode=PRIVATE)]
    common = Country.objects.filter(common=True).count()
    assert common == 8
    assert "Việt Nam" in names[:common]
    rest = names[common:]
    assert rest.index("Dominica") < rest.index("Đức") < rest.index("Ecuador")


@pytest.mark.django_db
def test_the_lists_are_the_same_in_both_modes() -> None:
    for kind in ReferenceList:
        assert list(list_reference(kind, mode=PUBLIC)) == list(list_reference(kind, mode=PRIVATE))


@pytest.mark.django_db
@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
def test_a_row_is_found_by_its_exact_code_in_its_own_list(mode: PrivacyMode) -> None:
    found = get_reference_by_code(ReferenceList.CURRENCY, "VND", mode=mode)
    assert found == Currency.objects.get(code="VND")
    for kind, code in ((ReferenceList.COUNTRY, "VND"), (ReferenceList.CURRENCY, "vnd")):
        with pytest.raises(ReferenceNotFound):
            get_reference_by_code(kind, code, mode=mode)


@pytest.mark.django_db
def test_names_are_checked_when_renamed() -> None:
    vietnam = Country.objects.get(code="VN")
    with pytest.raises(services.InvalidReferenceName):
        services.rename_reference(
            ReferenceList.COUNTRY, vietnam.pk, mode=PRIVATE, name_vi="  ", name_en="Vietnam"
        )
    with pytest.raises(services.InvalidReferenceName):
        services.rename_reference(
            ReferenceList.COUNTRY, vietnam.pk, mode=PRIVATE, name_vi="x" * 101, name_en="Vietnam"
        )
    renamed = services.rename_reference(
        ReferenceList.COUNTRY, vietnam.pk, mode=PRIVATE, name_vi="  Việt   Nam ", name_en="Viet Nam"
    )
    assert (renamed.name_vi, renamed.name_en) == ("Việt Nam", "Viet Nam")


@pytest.mark.django_db
def test_the_loader_ignores_keys_of_later_fields() -> None:
    # The data migration loads with the model as it was then; the file may have grown.
    rows = reference_loader.read_rows()
    first = rows["countries"][0]
    first["numeric"] = "004"
    Country.objects.filter(code=first["code"]).delete()
    models = {kind.value: model for kind, model in REFERENCE_MODELS.items()}
    reference_loader.insert_missing(models, rows)
    assert Country.objects.filter(code=first["code"]).exists()
