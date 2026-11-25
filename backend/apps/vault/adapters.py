"""SQLite FTS5 behind small functions (Pattern: Adapter). The only raw SQL in `vault`.

Callers pass normalized text (`shared.text.normalize_name`): it has no punctuation, so
every token can be quoted safely. Results are `EntryName` ids as strings; callers join
them back to `EntryName` and apply visibility, so rows of deleted names never surface.
"""

from __future__ import annotations

from django.db import connection

WORDS = "vault_name_words"
TRIGRAM = "vault_name_trigram"
TRIGRAM_MIN_LENGTH = 3  # the trigram tokenizer cannot match fewer characters


def index_name(name_id: str, normalized: str) -> None:
    with connection.cursor() as cursor:
        for table in (WORDS, TRIGRAM):
            cursor.execute(
                f"INSERT INTO {table} (normalized, name_id) VALUES (%s, %s)",  # noqa: S608 - fixed table names
                [normalized, name_id],
            )


def unindex_name(name_id: str) -> None:
    with connection.cursor() as cursor:
        for table in (WORDS, TRIGRAM):
            cursor.execute(f"DELETE FROM {table} WHERE name_id = %s", [name_id])  # noqa: S608


def _quoted(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def match_words(normalized_query: str, *, limit: int) -> list[str]:
    """Names sharing at least one word with the query, best (BM25) first."""
    tokens = normalized_query.split()
    if not tokens:
        return []
    expression = " OR ".join(_quoted(token) for token in tokens)
    with connection.cursor() as cursor:
        cursor.execute(
            f"SELECT name_id FROM {WORDS} WHERE {WORDS} MATCH %s ORDER BY bm25({WORDS}) LIMIT %s",  # noqa: S608
            [expression, limit],
        )
        return [row[0] for row in cursor.fetchall()]


def match_substring(normalized_query: str, *, limit: int) -> list[str]:
    """Names that contain the query, or that the query contains (for CJK scripts)."""
    if not normalized_query:
        return []
    with connection.cursor() as cursor:
        if len(normalized_query) >= TRIGRAM_MIN_LENGTH:
            cursor.execute(
                f"SELECT name_id FROM {TRIGRAM} WHERE {TRIGRAM} MATCH %s LIMIT %s",  # noqa: S608
                [_quoted(normalized_query), limit],
            )
        else:
            cursor.execute(
                f"SELECT name_id FROM {TRIGRAM} WHERE instr(normalized, %s) > 0 LIMIT %s",  # noqa: S608
                [normalized_query, limit],
            )
        containing = [row[0] for row in cursor.fetchall()]
        cursor.execute(
            f"SELECT name_id FROM {TRIGRAM} WHERE instr(%s, normalized) > 0 LIMIT %s",  # noqa: S608
            [normalized_query, limit],
        )
        contained = [row[0] for row in cursor.fetchall()]
    return list(dict.fromkeys(containing + contained))
