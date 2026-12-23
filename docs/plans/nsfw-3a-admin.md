# N3a — The admin opens without the PIN

**Goal.** After the login the admin just works and shows everything but NSFW. "Mở NSFW" in the header asks for the PIN; from then on the
admin also shows NSFW entries, with a column and a filter, until it is closed. Runs after N2b. The API sections come in N3c.

**Read first.** `docs/privacy.md`, `docs/plans/nsfw-only.md` (The rule), `docs/modules/users.md` → Slice 2, `docs/modules/sync.md` where it describes the conflict
page and "Máy này". Where a spec says "PRIVATE-mode tool", this plan wins.

The mode keeps its name: PRIVATE = the PIN was entered and has not run out. Nothing changes in how it opens and ends (10 minutes, the button, a restart, logout).

## Opening and closing (`users`)
- `_admin_gate` goes: no admin page asks for the PIN by itself (owner, 2026-12-23: only seeing, adding, changing and marking NSFW needs it, and changing the PIN).
- The login account page (`/admin/users/`) no longer sets a password without the old one: its "đổi mật khẩu" link leads to Django's own
  `password_change` page, which asks for it; the by-id password form answers with a redirect there.
- Header, PUBLIC: link "Mở NSFW" → PIN page, `next` = this page's path. PRIVATE: button "Đóng NSFW" (today's "Khóa"), which goes to the admin home. "Đổi PIN" in both.
- The idle guard script (leave after 10 minutes, ask the server every 15 seconds) runs only in PRIVATE mode, where the page may show an NSFW entry. It still leaves to the PIN
  page: that request is passive, so two idle tabs cannot keep each other open. A normal page has no such script and is never taken away.
- The PIN page says "Phần NSFW đang đóng. Nhập PIN để mở." and has the link "Về trang chính (không cần PIN)".
- With no PIN set yet the admin opens too; "Mở NSFW" leads to setting one, as now.
- "Các hành động gần đây" on the admin home goes in both modes: it lists ids of any record, which tell the owner nothing.

## Entry pages (`vault.admin_kit`)
- The NSFW box, the column "NSFW" (✓) and the filter "NSFW" (Có / Không) are there only in PRIVATE mode and only for kinds that can have the mark (the box also on
  an entry that has it). Create paths read `data.get("nsfw", False)`; a posted `nsfw` without the PIN is ignored by the form, because the field is not in it.
  A page carries the mode it was made in: saved after the PIN ended, a page made with it writes nothing and leads to the PIN page; a page made without it is
  handled without it even if the PIN was entered since, so what it did not show stays (review).
- **Order needs no PIN any more** for the people of a story or film. A move in PUBLIC mode gives the visible rows, in their new order, the same set of
  positions they had; hidden rows keep theirs. In PRIVATE mode it renumbers all rows as now. `CreditOrderNeedsPrivateMode` goes. The answer never differs because of a hidden row.
  (Collection items: N3b.)
- **Holder of an account, source story of a film** change without the PIN (owner, 2026-12-23), unless the present one is hidden (NSFW): then the change is refused as a
  form error, "Ô này đang gắn với một mục NSFW. Nhập PIN để đổi." Resending the value shown (empty) still writes nothing. API and admin alike. An NSFW account of a normal person stays as it
  is: the person's normal page lists the other accounts only.
- Feed: searching, fetching and saving items work in both modes. The search cache key keeps the mode.
- Any other `request_mode(...) is PRIVATE` check that only repeats the old gate goes. Keep one only where this plan names it.

## Import (owner, 2026-12-23)
- Works without the PIN. A row that says NSFW is then an error, "Mục NSFW: nhập PIN để nhập.", and shows only its row label (a Markdown file: "File {n}", its name is the title), never its name or matches. Above the table:
  "File có {n} mục NSFW. Nhập PIN để nhập cả file." with the button "Nhập PIN" → PIN page, `next` = this import page, which on GET shows the waiting file's preview again, now with the PIN: nothing is
  uploaded twice. Taking those rows out of the file works too.
- Dedup of a normal row against a hidden entry: "Đã có" with "Đã có trong mục NSFW", or "Có thể trùng" with "Có thể trùng với một mục NSFW", ticked as those states are today, no link or name.
- A people name that matches only a hidden person counts as no match. `ImportNeedsPrivateMode` goes; if the PIN runs out before "Nhập", the NSFW rows become errors again and nothing is written.

## Outbox page ("Hộp thư đi")
Opens without the PIN and leaves out every change that touches an NSFW entry, by the rule for conflicts below; a change of a record that is gone is left out too (nobody can tell). With the PIN: all.

## Sync pages
- **Máy này** works in both modes: turn on, look, rename, folder, sync now, back up, ask for a resend. In PUBLIC mode nothing on it counts records:
  waiting changes read "Có thay đổi chưa gửi." / "Đã gửi hết." instead of a number; pictures read "Ảnh: đã giữ đủ trên máy này." / "Ảnh: còn ảnh chưa có trên máy
  này. App tự tải dần khi đang mở; cần Google Drive đang chạy và có mạng." (or today's low-disk sentence); keys read "Chưa sao lưu được chìa khóa của một số
  ảnh: …" with today's reason. In PRIVATE mode the texts stay as they are.
- **Xung đột**: PUBLIC mode lists and opens every conflict that touches no NSFW entry, and both choices work there. A new selector rule decides (fail closed; one function for
  conflicts and the outbox): a conflict is hidden when this machine's record or the incoming one is an NSFW entry, belongs or links to one here, names an entry unknown here, or when choosing a
  version would delete a record linked to one ("new here"). When an open one is hidden, the list and Máy này say "Có xung đột trong mục NSFW, nhập PIN để xem.", no number. A hidden
  id is 404. The open count on Máy này counts the visible ones in PUBLIC mode.
- `services.keep_here` / `take_there` find the conflict through the same selector with the mode.

## Tests first
1. Every admin page opens in PUBLIC mode after the login; anonymous → login. Header, texts and script per mode. "Đóng NSFW" → admin home. Idle: the PIN page GET does not extend the time. A password changes only with the old one.
2. **Admin canary (the safety net)**: with the canary factory's vault, PUBLIC mode, for every registered model admin: list, each filter value, search, add page, change page of a normal
  row, delete confirmation; plus every custom admin page (report, quick check, tree, search, ask, machine, conflicts). No canary and no hidden id in any answer; the change page of a
  hidden id answers like an unknown id; answers equal with and without the NSFW fixtures. Positive control: with the PIN the entry lists show the canary. Models are taken from
  `admin.site._registry` and pages from `get_urls()`, so a new one that nobody listed fails the test.
3. Forms: no NSFW box, column or filter without the PIN; a forged `nsfw=on` changes nothing; with the PIN box, column and filter work.
4. Order: property test over any mix of visible and hidden rows: visible rows end in the asked order, hidden rows keep their position, positions stay unique; same answers with and without
  hidden rows. PRIVATE mode as before. Outbox: only rows whose position changed.
5. Holder and source: every change from {none, normal} works without the PIN and one from a hidden one is refused with the fixed text; resending empty keeps the hidden link.
   Import: a file of normal rows without the PIN; a mixed file refused, no NSFW name on the page, then the PIN and the same file goes in; PIN ended in between; both dedup texts. Outbox page per rule.
6. Conflicts: each rule of "hidden" above (local, incoming, child, link, unknown entry, new here), list, detail, both choices, 404, the two notices, counts. A normal conflict is settled without the PIN.
7. Máy này in both modes: every button; the PUBLIC texts hold no number of records and are equal with and without NSFW changes waiting, except the yes/no line.

Run the focused tests of the apps touched and the admin canary, then lint, format, types, imports, messages; `--fast` once at the end.

**Done when** the tests pass and the owner can log in, use every normal page and settle a normal conflict without the PIN.
