from hypothesis import given
from hypothesis import strategies as st

from apps.collection.services import TypedRow, order_by_typed_numbers


def test_typed_number_moves_before_the_row_that_kept_it() -> None:
    assert order_by_typed_numbers(
        [
            TypedRow("A", 1, 1),
            TypedRow("B", 2, 2),
            TypedRow("C", 3, 3),
            TypedRow("D", 2, 4),
        ]
    ) == ["A", "D", "B", "C"]


def test_typed_numbers_order_ties_and_blank_rows() -> None:
    assert order_by_typed_numbers(
        [
            TypedRow("A", 2, 1),
            TypedRow("B", 2, 2),
            TypedRow("C", 2, 3),
            TypedRow("D", 2, None),
            TypedRow("E", 2, None),
            TypedRow("F", None, 4),
            TypedRow("G", None, None),
        ]
    ) == ["A", "C", "D", "E", "B", "F", "G"]
    assert order_by_typed_numbers([TypedRow("B", 1, 2), TypedRow("C", None, None)]) == ["B", "C"]


@given(st.lists(st.tuples(st.one_of(st.none(), st.integers(1, 8)), st.booleans()), max_size=20))
def test_typed_order_is_a_permutation(values: list[tuple[int | None, bool]]) -> None:
    rows = [TypedRow(i, typed, i + 1 if saved else None) for i, (typed, saved) in enumerate(values)]
    ordered = order_by_typed_numbers(rows)
    assert len(ordered) == len(rows)
    assert set(ordered) == set(range(len(rows)))
