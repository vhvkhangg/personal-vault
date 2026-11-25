"""SQLite FTS5 behind small functions (Pattern: Adapter). The only raw SQL in `vault`.

Callers pass normalized text (`shared.text.normalize_name`): it has no punctuation, so
every token can be quoted safely. Results are `EntryName` ids as 32-character hex (how
Django stores UUIDs in SQLite). They are deliberately unranked and unlimited: ranking or
cutting here would use statistics of PRIVATE names too, so callers filter by
visibility first and rank only what the mode may see.

Rows are removed by a database trigger when an `EntryName` row is deleted (migration
0005), so names of deleted entries cannot linger in the index.
"""

from __future__ import annotations

from django.db import connection

WORDS = "vault_name_words"
TRIGRAM = "vault_name_trigram"
TRIGRAM_MIN_LENGTH = 3  # the trigram tokenizer cannot match fewer characters


def index_name(name_id_hex: str, normalized: str) -> None:
    with connection.cursor() as cursor:
        for table in (WORDS, TRIGRAM):
            cursor.execute(
                f"INSERT INTO {table} (normalized, name_id) VALUES (%s, %s)",  # noqa: S608 - fixed table names
                [normalized, name_id_hex],
            )


def _quoted(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def match_words(normalized_query: str) -> list[str]:
    """Names sharing at least one word with the query."""
    tokens = normalized_query.split()
    if not tokens:
        return []
    expression = " OR ".join(_quoted(token) for token in tokens)
    with connection.cursor() as cursor:
        cursor.execute(f"SELECT name_id FROM {WORDS} WHERE {WORDS} MATCH %s", [expression])  # noqa: S608
        return [row[0] for row in cursor.fetchall()]


def match_substring(normalized_query: str) -> list[str]:
    """Names that contain the query, or that the query contains (for CJK scripts)."""
    if not normalized_query:
        return []
    with connection.cursor() as cursor:
        if len(normalized_query) >= TRIGRAM_MIN_LENGTH:
            cursor.execute(
                f"SELECT name_id FROM {TRIGRAM} WHERE {TRIGRAM} MATCH %s",  # noqa: S608
                [_quoted(normalized_query)],
            )
        else:
            cursor.execute(
                f"SELECT name_id FROM {TRIGRAM} WHERE instr(normalized, %s) > 0",  # noqa: S608
                [normalized_query],
            )
        containing = [row[0] for row in cursor.fetchall()]
        cursor.execute(
            f"SELECT name_id FROM {TRIGRAM} WHERE instr(%s, normalized) > 0",  # noqa: S608
            [normalized_query],
        )
        contained = [row[0] for row in cursor.fetchall()]
    return list(dict.fromkeys(containing + contained))
