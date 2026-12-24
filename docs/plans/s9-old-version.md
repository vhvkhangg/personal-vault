# S9 — Getting an old version back: design

**Goal.** The owner gets one record back as a backup has it, changed or deleted, without restoring everything. Two slices:
**S9a** looks into a backup and compares it with now (reads only); **S9b** takes one record back. S9a's spec: `docs/modules/sync.md` →
Looking into a backup (S9a). Redesigned 2026-12-24: Codex refuted two ways of writing back, each time by running it.

## The two decisions that carry the design
1. **A backup is read as plain data, by a process of its own, in memory.** The app unseals the copy and hands it to a short-lived child
   on its standard input; the child loads it into an in-memory SQLite (`deserialize`; tried 2026-12-24 on a `VACUUM INTO` copy one migration
   back, 3.3 s), migrates it, answers with every synced record as JSON and ends. No plain file is ever written, so nothing is left to
   sweep, and the app's own connections, caches, callbacks and threads never meet the copy.
2. **A deleted record comes back as a new record, with a new random id each time.** Its delete stays a delete for good, so the purge and all
   it took keep their effect on both machines, whether or not the delete was sent, was made on both, or was of a record never sent.
   Rejected: the old id over its tombstone (a picture became visible in PUBLIC on the other machine), and an id derived from the old one (two
   machines taking different versions back met under one id: again a picture in PUBLIC, with no conflict).
   A record **still here** (changed, or in the trash) keeps its id: taking it back is an ordinary edit.

## S9a — look and compare
### Reading a backup
- `config/settings/backup_copy.py`, of the child only: imports `base`; database `:memory:` with `temp_store=MEMORY`; no data dir, key store entry,
  sync folder or Ollama; logging off.
- Command `read_backup_copy` (refuses any other settings). Reads the file from stdin; then integrity; owner; no applied migration that is not on disk, **of
  any app** (`_check_schema` lets one of a wholly new app through: one shared function fixes both); migrates; prints one JSON object: the problem
  (damaged, newer), or the owner (name, id) and `[[entity, id, record], …]` from `sync.records.every_record()`, which wraps a batched
  `vault.internal.every_record()` (one query per table). The ids of each synced table are read before migrating too: a record that a migration
  added to a table already there is left out (vault 0019 makes a tag group under a fixed id), and a seed (`SEED_REV`) of a table that is new too. A failure is an exit code, never an error's text.
- `sync/services/open_backup.py`:
  - `own_backups(*, mode) -> list[BackupFile]`: this machine's, newest first, by name only.
  - `open_backup(at, *, mode, now) -> OpenBackup` (`at`: the stamp in the file's name; result: local time and
    `records: dict[(entity, id), record]`, `repr=False`). Under `using_folder()` for its whole length, outside any transaction: the restore page (S8) and a
    folder change refuse meanwhile, a sync and a backup go on. The child gets a short list of environment variables, no key store
    (`PYTHON_KEYRING_BACKEND` null), stderr thrown away, 2 minutes, then it is killed (tried: the real Python behind the launcher goes too).
    Its answer is checked: exactly this machine's name and id, and the expected shape.
  - The records of the **last** opened backup stay in memory, only there, for 10 minutes after their last use (checked at every read, and a daemon
    timer drops them), known by folder, machine id and file name. Without it a list, a search and five records would cost half a minute, and a
    backup being looked at survives its own pruning. One opening at a time; a second request waits at most 30 s, then "busy".
  - Both refuse any mode but PRIVATE before they look at anything.
### Comparing (`sync/old_versions.py`, reads only, no write path)
- The functions that turn a record into comparison rows move from `sync/selectors.py` into `sync/comparison.py`, used by the
  conflict page and here. A link's name comes from a small `Protocol` (`LinkNames`): the conflict page's as it is; here the live
  name, else the backup's with " (đã mất)". Fixed on the way: `kind` is left out for entries only; today a relationship changed from friend to
  family shows no difference on the conflict page either.
- **Content, not `rev`**: both sides in one JSON form (`shared/plain_json.py`, the `encode` of `bundle.py` moved there). Equal when the fields the
  page shows are, but for: `updated_at`; the place of a credit or collection item (`_STORED_PLACES`; the order of tag groups counts);
  `deleted_at`, of which only "in the trash or not" counts; the ids of child rows; and their order, except where the model's own
  `ordering` uses the id: then that ordering counts (follow decisions: the day, then the id).
- **Amounts read as money**: a small declarative registry in `sync/hooks.py` (finance registers `amount`, `to_amount`, `opening_balance` with the links that lead
  to their currency), so the page shows `format_amount` with the currency's code, on the conflict page too (its known limit goes). The raw
  150000 for 1 500.00 USD would be copied back a hundred times too large.
- The live side is read whole inside one short transaction, compared after it.
- `differences(opened, *, mode, search="") -> Differences`: gone (in the backup, not here) and changed; what is only here is not listed. A gone
  record that went with another one of the backup that is gone too is not a line of its own, it is counted on that one's page: the newest tombstone
  of the other (outbox or `sync.Tombstone`) names it in its `took`. A ledger entry deleted before its wallet is not in there and stays a line.
- `old_version(opened, entity, entity_id, *, mode) -> OldVersion | None`: state (gone, in the trash, changed, equal, not in this
  backup), the rows, and what is gone beside it by kind. `entity` must be a synced record kind, checked before any read.
### Pages (`sync/admin.py`, templates)
Backups → list (search and page number in the POST body) → record, and from an entry's own page → its backups → record. Addresses hold
the backup's stamp, the record kind and the id. Every view asks for PRIVATE first, else the PIN page with the way back, and **again after the
page is rendered**: `shared.privacy.still_private(request)`, answered by `users` (`sync` may not import it), reads the session as stored now, and when it is not PRIVATE any more keeps this
request from saving its old one (Django would answer 400 instead of the PIN page). An opening takes seconds, and a request marked passive saves no session,
so nothing else would stop it. Fixed titles, `autocomplete="off"`, `sensitive_variables`,
`sensitive_post_parameters`, nothing private in messages.

## S9b — take back (settled here; its own spec, plan and Codex check come after S9a)
- **One transaction** (IMMEDIATE), and first inside it: the stored session is still PRIVATE; a digest of all the page showed is still the same (the backup's record,
  the record here, what comes with it and what does not).
- **Still here**: refused with an open conflict. The old rows are written with a new rev, recorded with `record_change` based on the rev here, so changes
  not sent yet keep their place. The **NSFW mark stays as it is now**. A backup that has the mark while the record here has not: refused, "Khi đó mục
  này là NSFW. Đánh dấu NSFW cho nó trước rồi lấy lại.", or its old text would reach PUBLIC and the AI's index.
- **Gone**: a new record with the backup's content. The mark is shown and asked, as in the backup by default (it may have been set after it). What was
  beside it is offered row by row, ticked, but for a row with a delete of its own; only rows whose other end is here, or comes back
  too; the rest is named with what to take back first. A link that may be empty and whose target is gone is emptied, and named.
  - Not twice by mistake: a small table of this machine (old id, new id; not synced) turns its line into "Đã lấy lại" with a link. On the other machine the page
    warns when an entry of that kind and name is here.
  - Pictures: both sealed files, original and small, are copied under the new id; the key is still here (`MediaKey`) or in the folder; without file or
    key the picture is named and left out. Where a primary one is now, it comes back as an ordinary one.
  - Collection places: only where the marks agree; the others are named.
  - Not taken back at all, only shown: a gone **ledger entry** (owner, 2026-12-24; both machines may take it back, each under a new id, and the money counts twice with no conflict), and a
    picture or link **alone** of an entry that is or was NSFW (the other machine may take the mark off before it arrives).
- **The module's own rules decide.** A registry beside `vault/record_checks.py`: each module checks the record **as it is now and as it would be**, before the
  write, with the function its service uses (wallet dates and closed wallets, ledger dates, one tag of a single-choice group, one "me", account keys,
  collection members…). A refusal carries the module's own text. An architecture test asks every synced model for a check or a written reason.
- Afterwards: a redirect to a page that asks for the mode again and shows the outcome.
- Tests: every case Codex ran, with two machines; every synced kind, changed and gone.

**Open for S9b**: a wallet date taken back while the other machine adds an
older entry: an ordinary edit has the same gap today. Whether a tag goes back on its entries, and links the delete emptied (a film's
source story, an account's holder).

## Order of work
S9a in two jobs, each passing the gate alone: **a1** reading a backup, **a2** comparing and the pages. No ask-first item: no dependency,
migration, sync format or privacy rule changes.
