# Sync and restore safety (group 3 of `pre9-review.md`)

Design for the owner to approve; each slice then gets its spec section in `sync.md` (or
`media.md`) and a plan. Checked in the code by Claude and Codex (2026-12-21). No real bundle or
backup exists yet, so formats can still change freely.

## Decisions inside each item
- **C3** Drop the timestamp rule (`_covered_prefix`, `_written_ms`, the push's raised time):
  since version 2 an item carries its chain in `earlier_revs`, which proves ancestry. A chain
  that does not connect is never ordered by id.
- **New: a purged record comes back.** Created, backed up unsent, purged, pushed: the push
  leaves the whole chain out, so a restore sends the creation again. A tombstone travels
  even when the creation did not.
- **New: a resend after a restore is incomplete.** Applying an own bundle again records no
  outbox history, so a later "send again" leaves those records out. Record it as sent changes.
- **C13, C6** One rule: a hide, or the delete of an entry or an image, that is readable in a
  file of the other machine but not applied yet hides the record here. It covers received
  bundles that wait and readable files after a gap; the latter are kept in their own table
  (machine, number), never as a receipt, because the highest receipt number drives the pull.
  They follow the saved hides' life: unhide refused, moved when given up, ended when applied.
- **New: a lost PRIVATE pin.** A saved hide of an entry already PRIVATE by its module default
  is written as an explicit PRIVATE, so a later change of the default cannot show it.
- **C1** A tombstone lists what goes with it (`entity`, `id`, `rev` of each dependent, links
  that become empty included). A dependent here that is not listed at its rev holds the delete
  as "máy kia đã xóa". The same list guards the delete button of the conflict page.
- **C2** The receiver keeps the SHA-256 of each received file. A file with a received number
  and other content (or Drive's `… (1)` copy) is a problem line with the existing button
  "nhờ máy kia gửi lại" from that number: the writer sends again and gets back what it lost
  (slice 8 and 9 rules). Simpler than an exchange between the machines before a restore,
  which would need the other machine to be on. Known limit: found at the next sync, not before.
- **C4** Restore reads the current database, WAL included, when it can: everything more hidden
  there (NSFW, explicit PRIVATE, images, waiting hides) becomes a local hide after the
  catch-up, absent records included, and a record purged there stays purged. When it cannot
  (new or dead disk), the restored machine asks the other one to send again everything after
  the last bundle the backup knew, and says so until the answer arrives.
- **C9** `restore_backup <file> --machine <name>` when the database is missing or damaged: the
  name must match the backup's file name, the machine inside it and the machine file in
  `PV-Sync`; the passphrase is typed (hidden) if Windows does not hold it. A locked file is
  not a damaged one: it stops.
- **A7** The daily backup also holds the sealed image keys (a new, versioned file format; a
  different existing key is never replaced). `PV_COPY_DIR` (optional): a folder on another disk
  that gets new images and backups; deletions are not copied there.
- **A5** `scripts\view-backup.cmd <file>`: the backup opens in the app on another port, view
  only, with login and PIN, its own cookies, a banner with its date, and sync, backup, feed and
  Ollama off; the unsealed copy is removed on exit (a crash: at the next run).
- **A9** Sample bundles and backups of the final format, made-up data, kept as test files.
- **A8** A test with two data folders, one sync folder and the real commands in separate
  processes; then the owner's rehearsal on the two machines (Phase 5 slice 10).

## Slices (each ≤ ~400 changed lines)
| Slice | Items | Approval |
|:--|:--|:--|
| S1 | C3, purged record, resend history | — |
| S2 | C13, lost pin | privacy (stricter) |
| S3 | C6 | privacy (stricter), migration |
| S4 | C1 | bundle version 3 |
| S5 | C2 | migration |
| S6 | C4, C9 | — |
| S7 | A7: keys, then the second disk | backup format, new setting |
| S8 | A5 | — |
| S9 | A9, A8 | — |

Version 2 bundles are refused, as version 1 was. Codex reviews every slice while its plan lasts,
S1–S6 first.
