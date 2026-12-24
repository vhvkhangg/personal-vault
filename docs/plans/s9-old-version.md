# S9b — Taking an old version back: design

**Goal.** The owner gets one record back as a backup has it, changed or deleted, without restoring everything. S9a, looking into a backup and
comparing it with now, is done: `docs/modules/sync.md` → Looking into a backup (S9a). What follows is settled (2026-12-24; Codex refuted two ways of
writing back, each time by running it); S9b still needs its own spec with the owner's approval, plan and Codex check before any code.

## The decision that carries the design
**A deleted record comes back as a new record, with a new random id each time.** Its delete stays a delete for good, so the purge and all
it took keep their effect on both machines, whether or not the delete was sent, was made on both, or was of a record never sent.
Rejected: the old id over its tombstone (a picture became visible in PUBLIC on the other machine), and an id derived from the old one (two
machines taking different versions back met under one id: again a picture in PUBLIC, with no conflict).
A record **still here** (changed, or in the trash) keeps its id: taking it back is an ordinary edit.

## What S9a gives it
- `services.open_backup(stamp, mode=, now=)`: every record of one backup as plain data, in memory for 10 minutes after its last use.
- `sync/old_versions.py`: `old_version()` (its state, the rows then and now, what went with it), `differences()`.
- `sync/admin_old_versions.py`: the record's page, where the button goes; `_only_with_pin`, which asks for the PIN again when the page is ready.
- `shared.privacy.still_private(request)`: whether the stored session is PRIVATE now, the click at hand counted.

## How it writes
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
