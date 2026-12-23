# Only NSFW is hidden

Owner (2026-12-22): the PUBLIC/PRIVATE split goes. It was meant for using the app in public places, which will hardly
happen, and it makes the app complicated and full of rare leaks. Everything shows normally; only NSFW is hidden, in a
section of its own behind the PIN. Replaces `docs/privacy.md` slice by slice; that file describes the code until then.

## The rule
1. **An entry is hidden only when it is marked NSFW.** No other level, no default per module, no "Riêng tư" on a
   picture, no level per Reader folder. Finance, people in real life, "Chính tôi" and the journal show like the rest.
2. **Only stories, films, people and accounts can be NSFW**, and collections (owner, 2026-12-23): a normal collection holds only normal
   entries, an NSFW one only NSFW entries. What belongs to an entry (pictures, history) goes with it. A normal person may have an
   NSFW account: their normal page then lists only the others.
3. **A normal page is the same whether the PIN was entered or not.** It never shows, counts, suggests, links to or answers from
   an NSFW entry. NSFW entries have their own section with their own lists, search, trash and export.
   **The AI has no part in it** (owner, 2026-12-22): nothing NSFW is indexed for questions, and marking an entry drops its chunks.
   Inside it, links to normal entries work as usual.
4. **The section opens with the PIN** and closes after 10 minutes without use, with the lock button and when the app
   restarts, as today.
5. **NSFW is added, set and cleared only while the section is open** (owner), and nothing else asks for the PIN but changing the PIN (owner, 2026-12-23). Without the PIN no form has the box, and
   the service refuses it.
6. **Adding something already there as NSFW**: "Đã có trong mục NSFW", or "Có thể trùng với một mục NSFW", nothing else.
7. A request that does not say it comes from the section, or comes after it closed, is a normal one.

Kept, because it is cheap and already there: ids and never names in URLs and logs, `no-store`, sealed pictures and
bundles, the login password.

## How the owner uses it
- **Thêm truyện thường**: as today, one box less.
- **Thêm truyện NSFW**: open "NSFW", type the PIN, choose Truyện, add. It never appears in the list of stories.
- **Đánh dấu một truyện có sẵn**: with the section open, tick NSFW on the story: it moves to the section. Unticking moves it back.
- **An author with normal and NSFW stories**: the author's page lists the normal ones; opened from the section it lists both.
- **Until the UI (Phase 9)** the admin opens with the login alone and shows everything but NSFW; with the PIN it shows
  NSFW entries too, with a column and a filter. It is the only place where the two are together.

## Sync, backup, restore: the simplest that still never loses data
- **NSFW syncs like any other field.** Marked on the desktop, a story still shows on the laptop until its next sync (about
  15 minutes when both run; owner accepted). All code that hides ahead of time goes: hides read from waiting bundles, saved with
  receipts, carried by a resend or a give-up.
- **Conflicts** stay the owner's choice. One where either version is NSFW is shown only in the section; the normal page
  says "Có xung đột trong mục NSFW, nhập PIN để xem." so that it is not forgotten.
- **A restore gives back the backup plus everything already synced**, nothing more. What was deleted, marked or edited and not synced
  yet (at most about 15 minutes, estimate) is as it was before. The database it replaces is kept aside, never deleted.
- **It works on a damaged database and on a new computer**: the machine is chosen from the backups found; a file that is only in use
  stops it. Picture keys the old database still holds are added when it can be read: a key is never lost.
- No other machine is asked by itself after a restore. When a bundle is missing, the page says so with its button, as today.

## Slices (each with its own short spec part and plan)
- **N1 Sync without hides**: done 2026-12-23.
- **N2 One rule** (done 2026-12-23: `effective_sensitivity` becomes "is NSFW"; remove `sensitivity_override`, defaults and pin rules per kind, `Media.is_private`,
  Reader levels and `include_private`; NSFW only for the four kinds and only with the PIN;
  the AI index holds no NSFW entry, so a chunk needs no level. A migration drops the columns.
- **N3 The NSFW section**, three plans: **N3a** the admin opens without the PIN (`nsfw-3a-admin.md`); **N3b** normal and NSFW collections
  (`nsfw-3b-collections.md`); **N3c** the API: a request is for a normal page or for the section, instead of a mode; lists, search, dedup, trash and export
  follow it (questions to the AI exist only on normal pages). The leak scan stays, with NSFW as its only case, and gets much smaller.
  Direction for N3c (Claude, 2026-12-23): the section is a path, `/api/nsfw/…`, the same routes mounted a second time, because pictures and downloads
  cannot send a header. The PIN counts only there (and in the admin); closed, that path answers "nhập PIN". Lists, search, trash and export there hold only NSFW
  entries; a detail page and its links hold both. In the admin, the export page offers the NSFW entries as a separate file, only with the PIN.
- **N4 Restore** (rest of S7): damaged or missing database, new computer, picture keys.
  Also two rare cases Codex found in the N1 review, older than N1 (inference from the code, not reproduced): a notice "bundle refused" stays when the app stops
  after applying that bundle and before clearing it (clear it in the transaction that sets `applied_at`); after a restore, a version held in a conflict
  stays held although the other machine sends a later version made from it.
  And one from the N2b review (same label): replaying bundles into the restored copy starts the vector thread, which opens the live database (only the replaying thread is
  routed to the copy) and can block the file swap on Windows; replay inside `vectors.defer_vectors()`.
- Then S8–S11 of `sync-safety.md`, unchanged but simpler, and **choosing per field in a conflict** (owner, 2026-12-22): added beside
  "Giữ bản máy này" and "Lấy bản máy kia", which stay.

N1 comes first: nothing real is in the app yet, so hiding a little later in between harms nobody.

## Ask-first items (approved by the owner with this design, 2026-12-22)
- The privacy rules change as above (`docs/privacy.md`, `.claude/rules/privacy.md`, `AGENTS.md` hard rule 1).
- The bundle format loses the two dropped fields; no real bundle or backup exists.
- The migrations of N1 and N2 drop columns. Only development data exists: an entry marked Riêng tư there shows afterwards.
