"""SQLite FTS5 behind small functions (Pattern: Adapter). The only raw SQL in `vault`.

Callers pass normalized text (`shared.text.normalize_name`): it has no punctuation, so
every token can be quoted safely. Matches are returned as SQL (a subquery selecting
`EntryName` ids as 32-character hex, how Django stores UUIDs in SQLite), not as a Python
list, so a common word matching many names never exceeds SQLite's limit on query
parameters. They are deliberately unranked and unlimited: ranking or cutting here would
use statistics of PRIVATE names too, so callers filter by visibility first and rank only
what the mode may see.

Rows are removed by a database trigger when an `EntryName` row is deleted, found by
rowid through `vault_name_document` (migration 0012), so names of deleted entries
cannot linger in the index and a delete never scans it.
"""

from __future__ import annotations

from typing import Any

from django.db import connection
from django.db.models.expressions import RawSQL

WORDS = "vault_name_words"
TRIGRAM = "vault_name_trigram"
TRIGRAM_MIN_LENGTH = 3  # the trigram tokenizer cannot match fewer characters
NAME_DOCUMENT = "vault_name_document"  # name id → rowid of its FTS rows (migration 0012)


def index_name(name_id_hex: str, normalized: str) -> None:
    with connection.cursor() as cursor:
        rowid = _rowid(cursor, NAME_DOCUMENT, "name_id", name_id_hex)
        for table in (WORDS, TRIGRAM):
            cursor.execute(
                f"INSERT INTO {table} (rowid, normalized, name_id) VALUES (%s, %s, %s)",  # noqa: S608 - fixed table names
                [rowid, normalized, name_id_hex],
            )


def _rowid(cursor: Any, table: str, column: str, id_hex: str) -> int:
    """The FTS rowid mapped to this id (created if new), in one statement, so no other
    write can slip in between. Deletes then find the rows by rowid, never by a scan."""
    cursor.execute(
        f"INSERT INTO {table} ({column}) VALUES (%s) "  # noqa: S608 - fixed names
        f"ON CONFLICT({column}) DO UPDATE SET {column} = excluded.{column} RETURNING id",
        [id_hex],
    )
    return int(cursor.fetchone()[0])


def _quoted(token: str) -> str:
    return '"' + token.replace('"', '""') + '"'


def words_match(normalized_query: str) -> RawSQL:
    """Ids of names sharing at least one word with the query."""
    expression = " OR ".join(_quoted(token) for token in normalized_query.split()) or '""'
    sql = f"SELECT name_id FROM {WORDS} WHERE {WORDS} MATCH %s"  # noqa: S608 - fixed table
    # Fixed SQL text; the user's words are a bound parameter, never part of the SQL.
    return RawSQL(sql, [expression])  # noqa: S611


def substring_match(normalized_query: str) -> RawSQL:
    """Ids of names that contain the query, or that the query contains (CJK scripts)."""
    if len(normalized_query) >= TRIGRAM_MIN_LENGTH:
        containing = f"SELECT name_id FROM {TRIGRAM} WHERE {TRIGRAM} MATCH %s"  # noqa: S608
        first_param = _quoted(normalized_query)
    else:
        containing = f"SELECT name_id FROM {TRIGRAM} WHERE instr(normalized, %s) > 0"  # noqa: S608
        first_param = normalized_query
    contained = f"SELECT name_id FROM {TRIGRAM} WHERE instr(%s, normalized) > 0"  # noqa: S608
    # Fixed SQL text; the query is a bound parameter, never part of the SQL.
    return RawSQL(f"{containing} UNION {contained}", [first_param, normalized_query])  # noqa: S611


# --- search documents (docs/modules/vault.md → Slice 7) -------------------------------
# One row per entry in each table: `names`, `other` and the entry id as 32-character hex.
# The same rules as for names hold: matches are unranked and uncut SQL, and the caller
# filters them by visibility before ranking. `vault_search_document` maps each entry to
# the FTS rowid of its rows, so replacing or deleting a document is a rowid lookup, never
# a scan of the FTS tables (FTS5 cannot look up by an unindexed column).

SEARCH_WORDS = "vault_search_words"
SEARCH_TRIGRAM = "vault_search_trigram"
SEARCH_DOCUMENT = "vault_search_document"


def replace_document(entry_id_hex: str, *, names: str, other: str) -> None:
    with connection.cursor() as cursor:
        rowid = _rowid(cursor, SEARCH_DOCUMENT, "entry_id", entry_id_hex)
        for table in (SEARCH_WORDS, SEARCH_TRIGRAM):
            cursor.execute(f"DELETE FROM {table} WHERE rowid = %s", [rowid])  # noqa: S608 - fixed table names
            cursor.execute(
                f"INSERT INTO {table} (rowid, names, other, entry_id) VALUES (%s, %s, %s, %s)",  # noqa: S608 - fixed table names
                [rowid, names, other, entry_id_hex],
            )


def clear_documents() -> None:
    with connection.cursor() as cursor:
        for table in (SEARCH_WORDS, SEARCH_TRIGRAM, SEARCH_DOCUMENT):
            cursor.execute(f"DELETE FROM {table}")  # noqa: S608 - fixed table names


def document_words_match(normalized_query: str) -> RawSQL:
    """Ids of entries whose document has every word; the last word may be unfinished."""
    *words, last = normalized_query.split()
    expression = " AND ".join([*map(_quoted, words), f"{_quoted(last)} *"])
    sql = f"SELECT entry_id FROM {SEARCH_WORDS} WHERE {SEARCH_WORDS} MATCH %s"  # noqa: S608 - fixed table
    # Fixed SQL text; the user's words are a bound parameter, never part of the SQL.
    return RawSQL(sql, [expression])  # noqa: S611


def document_substring_match(normalized_query: str) -> RawSQL:
    """Ids of entries whose document contains the query (CJK scripts)."""
    if len(normalized_query) >= TRIGRAM_MIN_LENGTH:
        sql = f"SELECT entry_id FROM {SEARCH_TRIGRAM} WHERE {SEARCH_TRIGRAM} MATCH %s"  # noqa: S608
        params = [_quoted(normalized_query)]
    else:
        sql = (
            f"SELECT entry_id FROM {SEARCH_TRIGRAM} "  # noqa: S608 - fixed table
            "WHERE instr(names, %s) > 0 OR instr(other, %s) > 0"
        )
        params = [normalized_query, normalized_query]
    # Fixed SQL text; the query is a bound parameter, never part of the SQL.
    return RawSQL(sql, params)  # noqa: S611
