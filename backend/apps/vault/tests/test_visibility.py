"""The one visibility filter (docs/privacy.md → Effective sensitivity, Where filtering
happens)."""

from __future__ import annotations

import pytest
from django.contrib.contenttypes.models import ContentType
from django.db.models import Exists, Q
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.vault import kinds
from apps.vault.models import Entry
from apps.vault.selectors import visible
from apps.vault.sensitivity import annotated_sensitivity, effective_sensitivity, with_sensitivity
from apps.vault.tests.factories import (
    CONDITIONAL_KIND,
    JOINED_KIND,
    PIN_LIMITED_KIND,
    PRIVATE_KIND,
    PUBLIC_KIND,
    UNKNOWN_KIND,
    make_entry,
)
from shared.privacy import PrivacyMode, Sensitivity

PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE


def public_ids() -> set[object]:
    return set(visible(Entry.objects.all(), mode=PUBLIC).values_list("pk", flat=True))


@pytest.mark.django_db
def test_module_default_public_is_visible() -> None:
    entry = make_entry(kind=PUBLIC_KIND)
    assert public_ids() == {entry.pk}
    assert effective_sensitivity(entry) is Sensitivity.PUBLIC


@pytest.mark.django_db
def test_nsfw_is_always_private() -> None:
    entry = make_entry(kind=PUBLIC_KIND, override=Sensitivity.PUBLIC, nsfw=True)
    assert public_ids() == set()
    assert effective_sensitivity(entry) is Sensitivity.PRIVATE


@pytest.mark.django_db
def test_override_beats_the_module_default() -> None:
    hidden = make_entry(kind=PUBLIC_KIND, override=Sensitivity.PRIVATE)
    shown = make_entry(kind=PRIVATE_KIND, override=Sensitivity.PUBLIC)
    assert public_ids() == {shown.pk}
    assert effective_sensitivity(hidden) is Sensitivity.PRIVATE


@pytest.mark.django_db
def test_module_default_private_is_hidden() -> None:
    entry = make_entry(kind=PRIVATE_KIND)
    assert public_ids() == set()
    assert effective_sensitivity(entry) is Sensitivity.PRIVATE


@pytest.mark.django_db
def test_unregistered_kind_is_private() -> None:
    entry = make_entry(kind=UNKNOWN_KIND)
    blank = make_entry(kind="")
    assert public_ids() == set()
    assert effective_sensitivity(entry) is Sensitivity.PRIVATE
    assert effective_sensitivity(blank) is Sensitivity.PRIVATE


@pytest.mark.django_db
def test_conditional_default_uses_the_registered_condition() -> None:
    shown = make_entry(kind=CONDITIONAL_KIND, rating=7)
    hidden = make_entry(kind=CONDITIONAL_KIND, rating=2)
    unrated = make_entry(kind=CONDITIONAL_KIND)
    assert public_ids() == {shown.pk}
    assert effective_sensitivity(hidden) is Sensitivity.PRIVATE
    assert effective_sensitivity(unrated) is Sensitivity.PRIVATE


@pytest.mark.django_db
def test_private_mode_sees_everything() -> None:
    entries = {make_entry(kind=k).pk for k in (PUBLIC_KIND, PRIVATE_KIND, UNKNOWN_KIND)}
    seen = set(visible(Entry.objects.all(), mode=PRIVATE).values_list("pk", flat=True))
    assert seen == entries


@pytest.mark.django_db
def test_unknown_mode_is_treated_as_public() -> None:
    make_entry(kind=PRIVATE_KIND)
    shown = make_entry(kind=PUBLIC_KIND)
    weird: object = "PRIVATE "  # not a PrivacyMode member
    ids = set(visible(Entry.objects.all(), mode=weird).values_list("pk", flat=True))  # type: ignore[arg-type]
    assert ids == {shown.pk}


@pytest.mark.django_db
def test_counts_are_filtered_too() -> None:
    make_entry(kind=PUBLIC_KIND)
    make_entry(kind=PRIVATE_KIND)
    assert visible(Entry.objects.all(), mode=PUBLIC).count() == 1


# --- property: the database condition and the Python resolution always agree ------

entry_specs = st.lists(
    st.fixed_dictionaries(
        {
            "kind": st.sampled_from(
                [
                    PUBLIC_KIND,
                    PRIVATE_KIND,
                    CONDITIONAL_KIND,
                    JOINED_KIND,
                    UNKNOWN_KIND,
                    PIN_LIMITED_KIND,
                ]
            ),
            "override": st.sampled_from([None, Sensitivity.PUBLIC, Sensitivity.PRIVATE]),
            "nsfw": st.booleans(),
            "rating": st.one_of(st.none(), st.integers(min_value=1, max_value=10)),
        }
    ),
    max_size=12,
)


@pytest.mark.django_db
@settings(
    max_examples=40, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=entry_specs)
def test_visible_and_effective_sensitivity_agree(specs: list[dict[str, object]]) -> None:
    Entry.objects.all().delete()
    entries = [make_entry(**spec) for spec in specs]  # type: ignore[arg-type]
    expected = {e.pk for e in entries if effective_sensitivity(e) is Sensitivity.PUBLIC}
    assert public_ids() == expected
    annotated = with_sensitivity(Entry.objects.all())
    assert {e.pk for e in annotated if annotated_sensitivity(e) is Sensitivity.PUBLIC} == expected
    for entry in entries:
        if entry.nsfw:
            assert effective_sensitivity(entry) is Sensitivity.PRIVATE


@pytest.mark.django_db
def test_unregistered_kind_stays_private_even_with_a_public_override() -> None:
    # A newer machine may have rules for this kind that this machine does not know.
    entry = make_entry(kind=UNKNOWN_KIND, override=Sensitivity.PUBLIC)
    assert public_ids() == set()
    assert effective_sensitivity(entry) is Sensitivity.PRIVATE


def test_visible_refuses_child_records() -> None:
    with pytest.raises(TypeError):
        visible(ContentType.objects.all(), mode=PUBLIC)  # any model that is not an Entry


def test_registry_refuses_values_that_are_not_true_false_or_a_condition() -> None:
    for bad in (None, 0, 1, "yes"):
        with pytest.raises(TypeError):
            kinds.register("test.bad", public_by_default=bad)  # type: ignore[arg-type]
    assert "test.bad" not in kinds.REGISTRY


def test_registry_refuses_negated_conditions() -> None:
    # ~Q(...) also matches NULL / missing child rows, which would make unknowns PUBLIC.
    with pytest.raises(ValueError, match="plain lookups"):
        kinds.register("test.negated", public_by_default=~Q(rating=1))
    with pytest.raises(ValueError, match="plain lookups"):
        kinds.register("test.nested", public_by_default=Q(nsfw=False) & ~Q(rating=1))


def test_registering_the_same_rule_twice_is_harmless() -> None:
    kinds.register(PUBLIC_KIND, public_by_default=True)  # already registered: no error
    with pytest.raises(ValueError, match="another rule"):
        kinds.register(PUBLIC_KIND, public_by_default=False)


def test_registry_refuses_null_tests_and_malformed_kinds() -> None:
    for condition in (
        Q(rating__isnull=True),
        Q(rating=None),
        Q(Exists(Entry.objects.none())),
        Q(rating=1) ^ Q(nsfw=False),
        Q(pk__in=Entry.objects.exclude(nsfw=True)),
    ):
        with pytest.raises(ValueError, match="plain lookups"):
            kinds.register("test.unsafe", public_by_default=condition)
    for bad_kind in ("", "nodot", "Test.Upper", "a.b.c", "app.model\n"):
        with pytest.raises(ValueError, match="app_label"):
            kinds.register(bad_kind, public_by_default=True)


@pytest.mark.django_db
def test_joined_condition_without_a_child_row_is_private() -> None:
    entry = make_entry(kind=JOINED_KIND)  # a bare entry: no child row to join
    assert public_ids() == set()
    assert effective_sensitivity(entry) is Sensitivity.PRIVATE


@pytest.mark.django_db
def test_a_public_pin_counts_only_where_the_kind_allows_it() -> None:
    # "Chính tôi" (people) may never be pinned PUBLIC: the pin rule says where it counts.
    refused = make_entry(kind=PIN_LIMITED_KIND, override=Sensitivity.PUBLIC, rating=2)
    allowed = make_entry(kind=PIN_LIMITED_KIND, override=Sensitivity.PUBLIC, rating=7)
    assert effective_sensitivity(refused) is Sensitivity.PRIVATE
    assert effective_sensitivity(allowed) is Sensitivity.PUBLIC
    assert public_ids() == {allowed.pk}


def test_pin_rules_must_be_positive_conditions() -> None:
    with pytest.raises(ValueError, match="pin"):
        kinds.register("test.bad_pin", public_by_default=False, public_pin_allowed=~Q(rating=1))
    with pytest.raises(TypeError):
        kinds.register("test.bad_pin", public_by_default=False, public_pin_allowed=True)  # type: ignore[arg-type]
    assert "test.bad_pin" not in kinds.REGISTRY
