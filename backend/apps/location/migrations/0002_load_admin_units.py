"""Load the official Vietnamese administrative units, approved 2026-12-14."""

from typing import Any

from django.db import migrations

from apps.location.admin_units import apply_units, read_units


def load(apps: Any, schema_editor: Any) -> None:
    apply_units(
        apps.get_model("location", "Province"), apps.get_model("location", "Ward"),
        read_units(), using=schema_editor.connection.alias,
    )


class Migration(migrations.Migration):
    dependencies = [("location", "0001_initial")]

    # Reversing leaves the reference rows and the places still pointing at them intact.
    operations = [migrations.RunPython(load, migrations.RunPython.noop)]
