# Backup, sync and restore: what to simplify (proposal, 2026-12-24)

Is it more than one owner with two machines needs? Read-only audit; **nothing here is decided or started**. V verified (read or run),
I inference, E estimate. Today: 9,979 lines of code, 26,717 of tests (`backend/apps/sync`, V).

**Verdict.** Most of what is built earns its place; the largest cut that looked possible would lose a story without a word. One early
choice, a slow way to seal files, is worth undoing. The rest of the saving is in what is **not** built yet (most of S9b) and in how rare
findings are handled. The audit also found one privacy leak, which comes first.

## What to do, by value
| # | What | Why | Lines (E) | Risk · effort |
|:-|:-|:-|:-|:-|
| 1 | **Fix: an NSFW picture shows without the PIN** | The desktop marks a story NSFW and adds a picture; the laptop, not synced yet, edits the same story. The laptop then holds the story back as a conflict but takes the picture, and shows it in PUBLIC until the conflict is settled (V, run on synthetic data). `apply.py` `_hold_missing_links` only asks if the story exists; also hold a record whose entry has an NSFW version waiting (I) | small | low · S |
| 2 | **Change: seal with a key pair, not a passphrase** | The key is 256 random bits, yet every file goes through a step made slow to protect weak passwords: 1 s to seal, 1 s to open, against 1 ms with the key pair that pictures use (V). The busy-machine slice (+166 code, +880 tests) works around that. Nothing is in use yet, so old files need no support | −150 code, −650 tests | medium, sync format (ask first) · M |
| 3 | **Do smaller: S9b** | Take back only a record still here, trash included, as an ordinary edit; a purged one is only shown (S9a does that). The rest needs new ids, a table of what was taken back and checks in every module | 950, not 3,400 | low · M |
| 4 | **Add to the review rule** (below) | 33 jobs took 94 rounds (V); some late findings were rare and visible | not measured | low · S |
| 5 | **Split S11** | The test with two data folders (A8) right after 1 and 2: it plays the ordinary day where 1 was hiding. Sample files (A9) guard files of an earlier version: just before real use | none | low · S |
| 6 | **Keep S10**, one status line with the next step | Small, and the owner sees it every day | none | low · S |
| 7 | **Later**: full export that reads back, image check | Backups already open with standard tools; the sync page already says if all pictures are here | not spent now | low |
| 8 | **Maybe cut later**: the restore command | The restore page does the same | −100 code, −350 tests | low · S |

**What the small S9b loses:** the text of a purged entry is copied by hand from "Bản cũ". Pictures, ledger entries, credits, relationships, tags and
categories have no trash, so one deleted by itself is only shown, a picture only named. It keeps the PIN check inside the write, the refusal
while a conflict is open, the NSFW mark as it is now, and each module's rules. Build it with the choice per field in a conflict: same screen, same checks.

**Conditions for 2** (Codex): the public key is written nowhere (whoever has it can make a valid file); a file name gives nothing of the key away; "a later bundle was
seen, then vanished" stays known; Windows can store 13 such keys, not 15.

In `ideas.md`, unknown watch date and reading runs stay before real use: that history cannot be filled in later.

## Keep, and why
- **Replaying this machine's own bundles after a restore** (about 600 code, 3,000 tests, E). Without it 24 cases looked fine, but two ordinary ones broke (V, run): Drive
  brought two files in the wrong order and a story was gone from both machines with nothing shown; after a backup from before an NSFW mark, a picture of
  that story showed in PUBLIC. Today's code gets both right.
- **The way out of a lost or refused bundle**: it also helps when a bug of ours refuses one.
- **A backup with every push, fresh numbers after a restore, the delete list, restore without the old database**: each answers a dead disk, a wrong
  click or an old backup; without it data is lost silently.
- **One program at a time, moving the Drive folder, looking into a backup**: small or already paid for.

## The review rule
The owner's rule stands (`docs/workflow.md` → Rare cases). Four additions, so that it is applied the same way each time:
1. **Count accidents.** Ordinary here, so 0: Drive late or out of order, a machine off for weeks, both machines editing one record, restoring any listed
   backup, a PIN that ends while a page is open; nor does the reason for a restore count. "Rare" starts at 2.
2. **Silent loss or NSFW shown**: fixed at 0–1; at 2 or more fixed if small (about 20 lines, no new state) or by removing code, else told to the owner.
3. **Anything the owner can see** (a message, wrong words): fixed at 0–1; at 2 or more its price includes the review round it causes, so usually noted.
4. **Ask about the mechanism.** A second rare finding on a part already patched: can its cause, or the part, go? A plan names the real situation each part is
   for. "Hide early" (+303 code, +1,410 tests) was built and removed within a day.

Tried on ten past findings (`~/pv-agent/jobs`):
- **Still fixed, rightly (5):** a tag renamed on one machine and made again on the other; a retry that wrote a second bundle with one number; an image key not kept;
  a damaged key kept as good; two different bundles with one number plus a damaged file (three accidents: my first draft dropped it, hence point 2).
- **Noted, rightly (4):** a nonsense number from a damaged row; wording about an unreadable bundle (its fix caused one more finding); a roll-back beside another
  program's database; a warning missing for a damaged row whose data is kept.
- **Noted, open to argument (1):** an id sent as a number. The app never writes one; Codex would fix it.

So it drops some findings, not most: point 4 and smaller plans save more.

## Questions for the owner ("ok" takes every default)
1. **Fix the picture leak first?** Like locking the album but leaving a new photo on the table. Default: yes.
2. **Change the kind of key?** Today every file has a safe door that takes a second to turn, though nobody can guess the key. A normal door with that key is as safe,
   and a busy machine no longer gets stuck. Default: yes, now, while there are no old files.
3. **Is the small "lấy lại bản cũ" enough?** You overwrote a review: one button brings the old one back. You emptied a story from the trash: you see the old text and copy
   it. Default: yes, built with choosing per field.
4. **Add the four points to the review rule?** Two rare accidents at once that only give a wrong message are written down, not fixed. Default: yes.
5. **Rehearse two machines on made-up data before new sync features?** Like a fire drill before moving in. Default: yes, right after 1 and 2.
