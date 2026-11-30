"""Turn the typed authors and cast of stories and films into credits (owner, 2026-11-30).

Each work's `creators_text` (Tác giả for a story, Đạo diễn for a film) and `cast_text`
(Diễn viên) is split into names. A name links to the one live person with that name and
the same visibility as the work (PUBLIC with PUBLIC, the rest with the rest); otherwise a
new Người sáng tác is made once per name and visibility, PRIVATE when the work is not
PUBLIC (a trashed work counts as not PUBLIC), so a hidden work's text never becomes a
PUBLIC person (docs/modules/people.md → Slice 5 → Conversion).

Plain functions on the historical models (`/migration-review`): no app models or
services. So the visibility rules (kind defaults, role defaults, the "Chính tôi" pin
rule) and the index writes of `vault.adapters` are copied here as they were on
2026-11-30, frozen with this migration; whoever changes the FTS tables of vault 0004,
0009 or 0012 must check that this migration still runs on a fresh database. New people
get their name-index and search rows, and each converted work's search document is
rewritten without the typed names (its names, tags and review, as its search source).

Back (`restore`): the credits of the converted roles become typed text again and go;
the people made stay (they are entries now), and a second forward run reuses them,
except for a name that two people or more already share. The works' search documents
are not rewritten back (development only: `manage.py rebuild_search_index`).
"""

from __future__ import annotations

import re
import unicodedata
from typing import Any

from django.db import migrations

from shared.ids import new_id
from shared.text import has_letter_or_digit, normalize_name

SEPARATORS = re.compile(r"[,;、，/\n]+")
TYPED = {  # work kind -> (text field, role) pairs, in display order
    "fiction.fiction": (("creators_text", "author"),),
    "film.film": (("creators_text", "director"), ("cast_text", "actor")),
}
PUBLIC_ROLES = ("creator", "public_figure")
NAME_MAX_LENGTH = 500  # vault.EntryName.text


def split_names(text: str) -> list[str]:
    """The names in a typed list, in order, each once, trimmed and NFC."""
    names: list[str] = []
    for piece in SEPARATORS.split(unicodedata.normalize("NFC", text)):
        name = piece.strip()
        normalized = normalize_name(name)
        # The vault's name rule: a letter or digit, at most 500 characters.
        valid = has_letter_or_digit(normalized) and len(name) <= NAME_MAX_LENGTH
        if valid and name not in names:
            names.append(name)
    return names


def _public_work(work: Any) -> bool:
    live = work.deleted_at is None
    return live and not work.nsfw and work.sensitivity_override in (None, "PUBLIC")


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


def _index_document(cursor: Any, entry_id_hex: str, names: str, other: str = "") -> None:
    # As `vault.adapters.replace_document`.
    cursor.execute(
        "INSERT INTO vault_search_document (entry_id) VALUES (%s) "
        "ON CONFLICT(entry_id) DO UPDATE SET entry_id = excluded.entry_id RETURNING id",
        [entry_id_hex],
    )
    rowid = cursor.fetchone()[0]
    for table in ("vault_search_words", "vault_search_trigram"):
        cursor.execute(f"DELETE FROM {table} WHERE rowid = %s", [rowid])  # noqa: S608 - fixed table names
        cursor.execute(
            f"INSERT INTO {table} (rowid, names, other, entry_id) VALUES (%s, %s, %s, %s)",  # noqa: S608 - fixed table names
            [rowid, names, other, entry_id_hex],
        )


def _index_work(apps: Any, cursor: Any, work: Any) -> None:
    """As `vault.indexing.index_entry` with the work apps' search sources of this date:
    names (primary first), then tag names and the review; no person's name."""
    EntryName = apps.get_model("vault", "EntryName")
    names = EntryName.objects.filter(entry_id=work.pk).order_by("-is_primary", "id")
    tags = apps.get_model("vault", "Tag").objects.filter(entry_tags__entry_id=work.pk)
    texts = [*tags.order_by("name").values_list("name", flat=True), work.review]
    other = [normalized for text in texts if (normalized := normalize_name(text))]
    joined = " ".join(names.values_list("normalized", flat=True))
    _index_document(cursor, work.pk.hex, joined, " ".join(other))


def _person_for(
    apps: Any, cursor: Any, name: str, *, public: bool, made: dict[tuple[str, bool], Any]
) -> Any:
    Person = apps.get_model("people", "Person")
    normalized = normalize_name(name)
    if (normalized, public) in made:  # one person per name and visibility in this run
        return made[normalized, public]
    same_name = Person.objects.filter(deleted_at__isnull=True, names__normalized=normalized)
    matches = [p for p in same_name.distinct() if _public_person(p) is public]
    if len(matches) == 1:
        made[normalized, public] = matches[0]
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
    made[normalized, public] = person
    return person


def convert(apps: Any, schema_editor: Any) -> None:
    Credit = apps.get_model("people", "Credit")
    Entry = apps.get_model("vault", "Entry")
    models = {"fiction.fiction": ("fiction", "Fiction"), "film.film": ("film", "Film")}
    made: dict[tuple[str, bool], Any] = {}
    with schema_editor.connection.cursor() as cursor:
        for kind, fields in TYPED.items():
            for work in apps.get_model(*models[kind]).objects.order_by("pk"):
                position = Credit.objects.filter(work_id=work.pk).count()
                touched = set()
                for field, role in fields:
                    for name in split_names(getattr(work, field)):
                        person = _person_for(
                            apps, cursor, name, public=_public_work(work), made=made
                        )
                        _, created = Credit.objects.get_or_create(
                            work_id=work.pk, person_id=person.pk, role=role,
                            defaults={"position": position + 1},
                        )  # fmt: skip
                        position += created
                        if created:
                            touched.add(person.pk)
                if touched:  # a new rev for sync on both ends, no new date (link writes)
                    for pk in (work.pk, *touched):
                        Entry.objects.filter(pk=pk).update(rev=new_id())
                    _index_work(apps, cursor, work)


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
