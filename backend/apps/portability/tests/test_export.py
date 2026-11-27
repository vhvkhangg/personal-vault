"""Building an export file: registry, modes and order (docs/modules/portability.md)."""

from collections.abc import Callable
from datetime import UTC, datetime

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.fiction.tests.factories import make_fiction
from apps.film.tests.factories import make_film
from apps.people.tests.factories import make_person
from apps.portability.exporters import Exporter, ExportRow, Registry, UnknownModule
from apps.portability.selectors import IncludePrivateNeedsPrivateMode, export_module
from apps.vault import services as vault
from apps.vault.models import Entry, NameLanguage
from apps.vault.selectors import NotFoundError, visible
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
MAKERS: dict[str, Callable[..., Entry]] = {
    "fiction": make_fiction,
    "film": make_film,
    "people": make_person,
}  # one per registered exporter
NOW = datetime(2026, 6, 1, 20, 5, tzinfo=UTC)  # 2026-06-02 03:05 in Vietnam


def no_rows(*, mode: PrivacyMode) -> list[ExportRow]:
    return []


def test_a_module_registers_one_exporter() -> None:
    registry = Registry()
    exporter = Exporter(module="demo", title="Thử", columns=("Tên",), rows=no_rows)
    registry.register(exporter)
    assert registry.get("demo") is exporter
    assert registry.all() == [exporter]
    registry.register(exporter)  # the same one again: ready() ran twice
    other = Exporter(module="demo", title="Khác", columns=("Tên",), rows=no_rows)
    with pytest.raises(ValueError, match="demo"):
        registry.register(other)
    with pytest.raises(UnknownModule):
        registry.get("other")
    assert issubclass(UnknownModule, NotFoundError)  # answers 404 like a missing entry


@pytest.mark.django_db
def test_an_unknown_module_is_not_found() -> None:
    with pytest.raises(UnknownModule):
        export_module("nothing", mode=PRIVATE, include_private=False, now=NOW, fetch_site=None)


@pytest.mark.django_db
def test_public_export_leaves_out_private_and_trashed_entries() -> None:
    make_fiction("Công khai")
    hidden = make_fiction("Riêng CANARY-PRIVATE", nsfw=True)
    vault.add_name(
        hidden.pk, mode=PRIVATE, text="Bí danh CANARY", language=NameLanguage.EN,
        primary=False, now=NOW,
    )  # fmt: skip
    gone = make_fiction("Đã xóa")
    vault.trash_entry(gone.pk, mode=PRIVATE, now=NOW)
    for mode in (PUBLIC, PRIVATE):  # PUBLIC only by default, in both modes
        exported = export_module(
            "fiction", mode=mode, include_private=False, now=NOW, fetch_site=None
        )
        assert exported.file_name == "fiction.md"
        assert "Công khai" in exported.text
        assert "CANARY" not in exported.text
        assert "Đã xóa" not in exported.text
        assert "Xuất lúc 2026-06-02 03:05 (giờ Việt Nam) · 1 mục · chỉ mục công khai" in (
            exported.text
        )
        assert "Riêng tư" not in exported.text


@pytest.mark.django_db
def test_private_entries_need_private_mode_and_are_marked() -> None:
    make_fiction("Công khai")
    make_fiction("Riêng CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    with pytest.raises(IncludePrivateNeedsPrivateMode):
        export_module("fiction", mode=PUBLIC, include_private=True, now=NOW, fetch_site=None)
    exported = export_module(
        "fiction", mode=PRIVATE, include_private=True, now=NOW, fetch_site=None
    )
    assert exported.file_name == "fiction-all.md"
    assert "2 mục · gồm cả mục riêng tư" in exported.text
    lines = {line.split(" | ")[0].lstrip("| "): line for line in exported.text.splitlines()}
    assert lines["Riêng CANARY-PRIVATE"].endswith("| ✓ |")
    assert lines["Công khai"].endswith("|  |")
    assert "| Riêng tư |" in exported.text


@pytest.mark.django_db
def test_rows_follow_the_vietnamese_alphabet() -> None:
    for name in ("Em", "Đức", "Dương", "anh"):
        make_fiction(name)
    exported = export_module(
        "fiction", mode=PUBLIC, include_private=False, now=NOW, fetch_site=None
    )
    names = [line.split(" | ")[0].lstrip("| ") for line in exported.text.splitlines()[6:]]
    assert names == ["anh", "Dương", "Đức", "Em"]


# --- property: the PUBLIC export is the export without hidden entries ---------------

specs = st.lists(
    st.tuples(st.booleans(), st.sampled_from([None, Sensitivity.PUBLIC, Sensitivity.PRIVATE])),
    max_size=6,
)


@pytest.mark.django_db
@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=specs, module=st.sampled_from(sorted(MAKERS)))
def test_public_export_equals_the_export_without_hidden_entries(
    specs: list[tuple[bool, Sensitivity | None]], module: str
) -> None:
    Entry.objects.all().delete()
    for number, (nsfw, override) in enumerate(specs):
        hidden = nsfw or override is Sensitivity.PRIVATE  # NSFW wins over a PUBLIC pin
        name = f"Truyện {number} CANARY-PRIVATE" if hidden else f"Truyện {number}"
        MAKERS[module](name, nsfw=nsfw, override=override)

    def exported() -> str:
        return export_module(
            module, mode=PUBLIC, include_private=False, now=NOW, fetch_site=None
        ).text

    public = exported()
    Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk")).delete()
    assert public == exported()
    assert "CANARY" not in public
