from collections.abc import Iterator

import pytest

from apps.vault.tests.factories import registered_test_kinds


@pytest.fixture(autouse=True)
def test_kinds() -> Iterator[None]:
    with registered_test_kinds():
        yield
