"""Turn the typed authors and cast of stories and films into credits (owner, 2026-11-30).

Each work's `creators_text` (Tác giả for a story, Đạo diễn for a film) and `cast_text`
(Diễn viên) is split into names. A name links to the one live person with that name and
the same visibility as the work (PUBLIC with PUBLIC, the rest with the rest); otherwise a
new Người sáng tác is made, PRIVATE when the work is not PUBLIC, so a hidden work's text
never becomes a PUBLIC person (docs/modules/people.md → Slice 5 → Conversion).

Plain functions on the historical models (`/migration-review`): no app models or
services. New names get their name-index and search rows here, as `vault.adapters` would
write them; the works' own search documents keep the typed names until
`manage.py rebuild_search_index` runs. Running it twice changes nothing more.
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from django.db import migrations

from shared.ids import new_id
from shared.text import normalize_name

SEPARATORS = re.compile(r"[,;、，/\n]+")
TYPED = {  # work kind -> (text field, role) pairs, in display order
    "fiction.fiction": (("creators_text", "author"),),
    "film.film": (("creators_text", "director"), ("cast_text", "actor")),
}
PUBLIC_ROLES = ("creator", "public_figure")


def split_names(text: str) -> list[str]:
    """The names in a typed list, in order, each once, trimmed and NFC."""
    names: list[str] = []
    for piece in SEPARATORS.split(unicodedata.normalize("NFC", text)):
        name = piece.strip()
        if normalize_name(name) and name not in names:
            names.append(name)
    return names


def _public_work(work: Any) -> bool:
    return not work.nsfw and work.sensitivity_override in (None, "PUBLIC")


def _public_person(person: Any) -> bool:
    if person.nsfw:
        return False
    if person.sensitivity_override == "PUBLIC":
        return person.role != "me"  # "Chính tôi" is never PUBLIC
    return person.sensitivity_override is None and person.role in PUBLIC_ROLES


def _index_name(cursor: Any, name_id_hex: str, normalized: str) -> None:
    # As `vault.adapters.index_name`: a rowid for the name, then both FTS tables.
    cursor.execute(
        "INSERT INTO vault_name_document (name_id) VALUES (%s) "
        "ON CONFLICT(name_id) DO UPDATE SET name_id = excluded.name_id RETURNING id",
        [name_id_hex],
    )
    rowid = cursor.fetchone()[0]
    for table in ("vault_name_words", "vault_name_trigram"):
        cursor.execute(
            f"INSERT INTO {table} (rowid, normalized, name_id) VALUES (%s, %s, %s)",  # noqa: S608 - fixed table names
            [rowid, normalized, name_id_hex],
        )


def _index_document(cursor: Any, entry_id_hex: str, names: str) -> None:
    # As `vault.adapters.replace_document` for a new person: its name, nothing else.
    cursor.execute(
        "INSERT INTO vault_search_document (entry_id) VALUES (%s) "
        "ON CONFLICT(entry_id) DO UPDATE SET entry_id = excluded.entry_id RETURNING id",
        [entry_id_hex],
    )
    rowid = cursor.fetchone()[0]
    for table in ("vault_search_words", "vault_search_trigram"):
        cursor.execute(f"DELETE FROM {table} WHERE rowid = %s", [rowid])  # noqa: S608 - fixed table names
        cursor.execute(
            f"INSERT INTO {table} (rowid, names, other, entry_id) VALUES (%s, %s, '', %s)",  # noqa: S608 - fixed table names
            [rowid, names, entry_id_hex],
        )


def _person_for(apps: Any, cursor: Any, name: str, *, public: bool) -> Any:
    Person = apps.get_model("people", "Person")
    normalized = normalize_name(name)
    same_name = Person.objects.filter(deleted_at__isnull=True, names__normalized=normalized)
    matches = [p for p in same_name.distinct() if _public_person(p) is public]
    if len(matches) == 1:
        return matches[0]
    person = Person.objects.create(
        kind="people.person",
        role="creator",
        sensitivity_override=None if public else "PRIVATE",
    )
    entry_name = apps.get_model("vault", "EntryName").objects.create(
        entry_id=person.pk, text=name, language="other", normalized=normalized, is_primary=True
    )
    _index_name(cursor, entry_name.pk.hex, normalized)
    _index_document(cursor, person.pk.hex, normalized)
    return person


def convert(apps: Any, schema_editor: Any) -> None:
    Credit = apps.get_model("people", "Credit")
    Entry = apps.get_model("vault", "Entry")
    models = {"fiction.fiction": ("fiction", "Fiction"), "film.film": ("film", "Film")}
    with schema_editor.connection.cursor() as cursor:
        for kind, fields in TYPED.items():
            for work in apps.get_model(*models[kind]).objects.order_by("pk"):
                position = Credit.objects.filter(work_id=work.pk).count()
                added = False
                for field, role in fields:
                    for name in split_names(getattr(work, field)):
                        person = _person_for(apps, cursor, name, public=_public_work(work))
                        _, created = Credit.objects.get_or_create(
                            work_id=work.pk, person_id=person.pk, role=role,
                            defaults={"position": position + 1},
                        )  # fmt: skip
                        position += created
                        added |= created
                if added:  # a new rev for sync, no new date (as every link write)
                    Entry.objects.filter(pk=work.pk).update(rev=new_id())


def restore(apps: Any, schema_editor: Any) -> None:
    """Back: the credits of the converted roles become typed text again, then go."""
    Credit = apps.get_model("people", "Credit")
    EntryName = apps.get_model("vault", "EntryName")
    models = {"fiction.fiction": ("fiction", "Fiction"), "film.film": ("film", "Film")}
    for kind, fields in TYPED.items():
        Model = apps.get_model(*models[kind])
        for work in Model.objects.all():
            values = {}
            for field, role in fields:
                credits = Credit.objects.filter(work_id=work.pk, role=role).order_by(
                    "position", "pk"
                )
                names = []
                for credit in credits:
                    primary = EntryName.objects.filter(entry_id=credit.person_id, is_primary=True)
                    names += list(primary.values_list("text", flat=True)[:1])
                values[field] = ", ".join(names)
            Model.objects.filter(pk=work.pk).update(**values)
            Credit.objects.filter(work_id=work.pk, role__in=[r for _, r in fields]).delete()


class Migration(migrations.Migration):
    dependencies = [
        ("people", "0005_credits"),
        ("fiction", "0001_initial"),
        ("film", "0002_adapted_from"),
        ("vault", "0012_name_index_rowid_map"),
    ]

    operations = [migrations.RunPython(convert, restore)]
