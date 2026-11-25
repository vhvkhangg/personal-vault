import pytest
from django.core.management import call_command
from django.db import connection


@pytest.mark.django_db(transaction=True)
def test_project_migrations_run_backward_to_zero_and_forward_again() -> None:
    call_command("migrate", "vault", "zero", verbosity=0)
    assert "vault_entry" not in connection.introspection.table_names()
    call_command("migrate", verbosity=0)
    assert "vault_entry" in connection.introspection.table_names()
