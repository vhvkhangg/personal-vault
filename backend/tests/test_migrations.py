import pytest
from django.core.management import call_command
from django.db import connection


@pytest.mark.django_db(transaction=True)
def test_project_migrations_run_backward_to_zero_and_forward_again() -> None:
    for app in ("vault", "users"):
        call_command("migrate", app, "zero", verbosity=0)
    tables = connection.introspection.table_names()
    assert "vault_entry" not in tables
    assert "users_user" not in tables
    call_command("migrate", verbosity=0)
    tables = connection.introspection.table_names()
    assert {"vault_entry", "users_user"} <= set(tables)
