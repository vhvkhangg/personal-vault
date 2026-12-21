# People (`people`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 4 builds this module in
slices ([roadmap.md](../roadmap.md) → Phase 4), one section each: people and
relationships (1), accounts and platforms (2), the follow log (3), the quick check (4),
credits of works and "Chuyển thể từ" (5).

## Purpose
The people in the owner's life and media: the creators of stories and films, public
figures (KOL, idols), real-life acquaintances, and the owner ("Chính tôi"). Each person
has names, a few facts and links to other people.

## Default sensitivity
By role (brief §6.1): creators and public figures PUBLIC; acquaintances PRIVATE; the
owner always PRIVATE. NSFW → PRIVATE; a per-record override as for every entry, except
that "Chính tôi" can never be made PUBLIC: a PUBLIC override on it resolves to PRIVATE.

## Slice 1 — Person and Relationship

### What the owner gets
Add and edit people in admin (and the API) with their names in several languages, a
role, country, gender, birthday, height, weight and a note; link two people ("Gia đình: mẹ của…"); find them
in search and dedup; export them to markdown.

### Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Person` | `Entry` | `role` (`PersonRole`), `country` (FK `vault.Country`, PROTECT, null), `gender` (`Gender`, "" = unset), `birth_year` (small int, null, 1000–2100), `birth_month` + `birth_day` (small int, null; a real day of that month, 29/2 allowed), `height_cm` (small int, null, 50–250), `weight_kg` (small int, null, 20–300), `note` (text) | Names, tags, rating, favourite, trash from the vault |
| `Relationship` | — (links two persons) | `person_a`, `person_b` (FK `Person`, CASCADE), `kind` (`RelationshipKind`), `in_contact` (bool, default true), `description` (text ≤ 200) | `person_a` ≠ `person_b`; stored with the smaller id first, unique (a, b, kind) |

- `PersonRole` (Loại): Người sáng tác (creator: author, director, actor), Người của công
  chúng (public figure: KOL, idol, streamer), Người quen (acquaintance, real life),
  Chính tôi (me). At most one "Chính tôi" (a database constraint; one in the trash
  counts until it is purged).
- `Gender` (Giới tính): Nam, Nữ, Khác. The birthday is a month and a day, with or
  without the year (fans often know an idol's birthday but not the year). Gender,
  birthday, height and weight are mainly for public figures, but every role may have
  them: no rule depends on the role.
- `RelationshipKind`: Gia đình, Người yêu / vợ chồng, Bạn bè, Đồng nghiệp, Khác. A
  relationship links any two people of any role (a public figure and a creator, a
  creator and "Chính tôi"…). It has no direction; the description says it in words ("Lan
  là mẹ của tôi"). `in_contact` (Còn liên lạc) says whether the two still keep in touch
  (an old friend the owner lost touch with: no); the person's relationships can be
  filtered by it.
- The kind's default reads the role: `register("people.person",
  public_by_default=Q(person__role__in=["creator", "public_figure"]),
  public_pin_allowed=Q(person__role__in=["creator", "public_figure", "acquaintance"]))`
  (vault kinds registry; both positive conditions, so an unknown role stays PRIVATE).

### Use cases (services)
- `create_person(*, mode, now, names, role, details, nsfw, sensitivity_override)`
  (`details`: country, gender, birthday, height, weight, note): at least one name, the
  first primary; country by mode; every number in its range; a birthday needs both month
  and day and must exist (31/4 is refused); note NFC and trimmed. In PUBLIC mode a person that would be
  PRIVATE (an acquaintance, "Chính tôi", NSFW, an override) is refused, as for works.
- `update_person(entry_id, *, mode, now, changes)`: only the keys given; an empty change
  writes nothing. In PUBLIC mode a change that would hide the person (role to
  acquaintance) is refused and rolled back (`ensure_still_visible`); hiding on purpose is
  `set_sensitivity`'s job.
- `add_relationship(person_id, *, mode, now, other_id, kind, in_contact, description)`,
  `update_relationship(relationship_id, …)`, `remove_relationship(relationship_id, …)`:
  both persons resolve by mode (a hidden one is "not found"); a relationship is a
  synced record with its own `rev`, and a write leaves both persons' rev and
  `updated_at` alone (since Phase 5, [sync.md](sync.md) → Slice 1).
- Rules a person shares with works are reused, not copied: names through
  `vault.add_name`, the country through `get_reference` by mode, writes through
  `create_entry` / `save_with_stamp`.

### Reads (selectors)
- `list_people(*, mode, role, country_id, tag_ids)`: newest first, through
  `entry_rows`; the API pages it.
- `get_person(entry_id, *, mode)`: hidden, trashed and missing look alike (404).
- `list_relationships(person_id, *, mode, in_contact)`: the person's links whose **both**
  ends are visible and live, each with both people's ids, primary names and roles,
  sorted by kind and then by the other person's name;
  `in_contact` (optional) narrows them.
- One shared rule in `vault.selectors`: `visible_links(queryset, *, mode, ends)` keeps a
  row only when every end is visible and live (privacy.md → Derived data); relationships
  use it now, account and credit links later.
- Search: module search `module="people"`; the search source adds the note. Dedup kind
  `people.person` (two people may share a name: dedup warns, never blocks).

### API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/people` | List (query `role`, `country`, `tags`) |
| POST | `/api/people` | Create |
| GET | `/api/people/{id}` | Detail |
| PATCH | `/api/people/{id}` | Change |
| GET | `/api/people/{id}/relationships` | The person's visible relationships (query `in_contact`) |
| POST | `/api/people/{id}/relationships` | Add `{other, kind, in_contact, description}` |
| PATCH | `/api/relationships/{id}` | Change `kind`, `in_contact`, `description` |
| DELETE | `/api/relationships/{id}` | Remove |

Admin (PRIVATE mode): list, add, edit and delete-to-trash people through the services;
the person page shows the relationships; relationships are added and edited in their own
admin page through the services. The admin code that fiction and film share (trash on
delete, the primary-name field, live rows only) moves into one vault helper now that
people make the third copy (coding-principles → DRY).

### Export
`people.md`: Tên · Tên khác · Loại · Giới tính · Sinh nhật ("14/2" or "14/2/1995") ·
Quốc gia · Chiều cao (cm) · Cân nặng (kg) · Tag · Điểm · Yêu thích · Ghi chú. Relationships are not exported in this slice.

### Privacy notes
- Every read through `entry_rows` / `get_entry`; relationships through `visible_links`,
  so a link to a hidden person vanishes with no name, count or placeholder (brief §4.2.5).
- In PUBLIC mode an acquaintance, "Chính tôi" and their relationships never show, count
  or export; a public figure's relationship to an acquaintance shows on neither side.
- `note` and relationship descriptions follow their records; the search document holds
  only the person's own text, never a linked person's name.
- Canary: a PUBLIC creator and public figure; PRIVATE persons by role (acquaintance,
  "Chính tôi"), NSFW and override, one trashed; relationships public–public,
  public–private and private–private, with the canary in names, notes and descriptions;
  probes for every endpoint and filter, writes included.

### Tests (written first)
Roles and their default sensitivity (property test over role × NSFW × override); one
"Chính tôi"; create and update rules (ranges, birthdays that exist), PUBLIC-mode
refusals; relationships (no self link,
one order, duplicates refused, both ends by mode, its own rev); `visible_links`
(property test: a link shows exactly when both ends do); hidden and trashed → 404 on
every endpoint; search and dedup; export; admin through services; canary.

### Deferred
- "Chuyển thể từ" (a film adapted from a story) to slice 5, with the other links from
  works: a film then picks its source story, and the film list can filter "chuyển thể
  từ truyện", which is what the owner calls live action (owner, 2026-11-27).
- Personal documents and health for "Chính tôi" (later, with `media`); avatar (Phase 7);
  birthday and reminders (not planned yet).

Decisions (owner, 2026-11-27): app label `people`; roles Người sáng tác / Người của công
chúng / Người quen / Chính tôi with defaults PUBLIC / PUBLIC / PRIVATE / PRIVATE;
"Chính tôi" never PUBLIC, even with an override (a pin rule in the vault
kinds registry); gender, birthday, height and weight added; relationships between any
two people, with a "Còn liên lạc" mark; no direction or sensitivity of their own;
shared admin code extracted in this slice; "Chuyển thể từ" in slice 5.

## Slice 2 — Accounts and platforms

### What the owner gets
Social-media accounts in admin and the API: the platform, the handle, the platform's
own id, a link, the names seen on it, and, when the owner knows, the person behind it.
Every account is Công khai (shown in PUBLIC mode) unless the owner makes it Cá nhân
(only the owner sees it). Platforms come seeded (Douyin, TikTok, Facebook, Instagram,
Weibo, Xiaohongshu, Bilibili, YouTube, X, Patreon, Pixiv, Pixiv Fanbox) and the owner
can add more. The follow decisions come in slice 3, the quick check in slice 4.

### Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Platform` | — (a list, not an entry) | `name` (text ≤ 50, unique normalised), `seeded` (bool, read-only) | Seeded rows have fixed ids (a data migration, as for tags) |
| `Account` | `Entry` | `platform` (FK `Platform`, PROTECT), `handle` (text ≤ 100, null), `external_id` (text ≤ 100, null), `url` (text ≤ 500, null), `person` (FK `Person`, SET_NULL, null), `note` (text) | Names (display names, names seen in posts), tags, rating, favourite, trash from the vault |

- Công khai / Cá nhân is the account's sensitivity, not a field of its own (owner,
  2026-11-27): the kind is PUBLIC by default (`register("people.account",
  public_by_default=True)`), whoever owns the account (a KOL, a relative); the owner
  makes one Cá nhân with the vault's sensitivity (an override to PRIVATE), or ticks
  NSFW for an 18+ account (a Pixiv drawing 18+, an Instagram of suggestive photos),
  which is always PRIVATE. Hiding an account works from PUBLIC mode too; showing it
  again needs PRIVATE mode (vault rules).
- Identity (kept from the old repository): an account has at least one of handle,
  external id and link; one account per (platform, external id). The handle is stored
  without a leading "@" and NFC; handle and id are compared case-insensitively. A second
  account with the same handle on a platform is a warning (slice 4), not a refusal:
  handles change hands.
- The link is `http(s)://` only, never rendered as HTML here.
- `person` is a link between two entries (account and person): it is shown only when
  both are visible (privacy.md → Derived data), so a PUBLIC account of a PRIVATE person
  shows no person in PUBLIC mode. Deleting a person for good keeps the account and
  clears the link.

### Use cases (services)
- `create_account(*, mode, now, names, platform_id, identity, person_id, note, nsfw,
  sensitivity_override)`: the identity rules above; platform and person by mode (a
  hidden one is "not found"); in PUBLIC mode a Cá nhân or NSFW account is refused, as
  for every PRIVATE record. A clash on (platform, external id) answers "this account already
  exists" when the other account is visible (the quick check of slice 4 finds it), and
  the fixed private message "Đã có trong mục riêng tư" when it is hidden (privacy.md →
  Dedup).
- `update_account(entry_id, *, mode, now, changes)`: only the keys given; the same
  rules; an empty change writes nothing; sensitivity changes through the vault service.
  The person is compared with the one this mode sees (a hidden one reads as none):
  sending back what is shown writes nothing and keeps a hidden link; any other change of
  the person needs PRIVATE mode, with the same answer whether a hidden link exists
  (owner, 2026-11-29).
- `create_platform(*, mode, name)`, `rename_platform(platform_id, *, mode, name)`:
  PRIVATE mode only, like tag management; a seeded platform can be renamed but never
  deleted; a platform with accounts is never deleted.

### Reads (selectors)
- `list_accounts(*, mode, platform_id, person_id, tag_ids)`: newest first,
  through `entry_rows`; each row carries its person only when the person is visible.
- `get_account(entry_id, *, mode)`; `list_person_accounts(person_id, *, mode)`.
- `list_platforms(*, mode)`: seeded platforms always; one the owner added only when a
  visible account uses it in PUBLIC mode (its name could say something, as for tags);
  every platform in PRIVATE mode. Sorted in Vietnamese order.
- Search: `module="people"` covers accounts too; the search source adds handle,
  external id and note. Dedup kind `people.account` checks the account names.

### API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/accounts` | List (query `platform`, `person`, `tags`) |
| POST | `/api/accounts` | Create |
| GET | `/api/accounts/{id}` | Detail |
| PATCH | `/api/accounts/{id}` | Change |
| GET | `/api/people/{id}/accounts` | A person's visible accounts |
| GET | `/api/platforms` | Platforms this mode may see |
| POST | `/api/platforms` | Add a platform (PRIVATE mode) |
| PATCH | `/api/platforms/{id}` | Rename (PRIVATE mode) |

Admin: accounts through the services (trash on delete, via the shared admin kit) with
the person picked by name; platforms added and renamed there; the person page lists
their accounts.

### Export
`accounts.md`: Tên · Tên khác · Nền tảng · Handle · ID · Link · Người (only when
visible) · Tag · Điểm · Yêu thích · Ghi chú (the "Riêng tư" column marks Cá nhân
accounts in a `-all` file, and accounts that name a non-PUBLIC person, since the row
shows that person).

### Privacy notes
- Every read through `entry_rows` / `get_entry`; the person link through the
  both-ends rule; platforms the owner added through the same rule as tags.
- Handles, ids and links of a PRIVATE account are PRIVATE text: the canary puts the
  marker in them, in names and in notes.
- The identity clash answer follows the dedup rule: a hidden account is only "Đã có
  trong mục riêng tư", never its id, name or platform.
- Canary: Công khai accounts and Cá nhân ones (NSFW, override), one trashed; a PUBLIC account
  of a PRIVATE person; an owner-added platform used only by PRIVATE accounts, named with
  the canary; probes for every endpoint and filter, writes and the clash included.

### Tests (written first)
Identity rules (one of three, handle cleaning, unique id per platform, the clash answer
in both modes); default sensitivity, NSFW and override (property test); the person link
in both modes; platform rules (seeded fixed ids, PRIVATE-only management, visibility of
added ones); hidden and trashed → 404 on every endpoint; search by handle and id;
export; admin through services; canary.

### Deferred
- Avatar or screenshot (media, Phase 7); follow decisions (slice 3); the quick check by
  handle, id or link (slice 4).

Decisions (owner, 2026-11-27): Công khai / Cá nhân is the account's sensitivity (PUBLIC
by default for every account; Cá nhân by override or NSFW), not a field; at least one
of handle, id, link, one account per (platform, id), the same handle twice only warns;
twelve platforms seeded with fixed ids by a data migration (the nine of the brief plus
Patreon, Pixiv, Pixiv Fanbox); platforms managed in PRIVATE mode, an added one shown
in PUBLIC mode only when a PUBLIC account uses it; one person per account, kept when
the person is purged; avatar and screenshot with media (Phase 7).
After review (owner, 2026-11-29): changing an account's person needs PRIVATE mode
(resending what PUBLIC mode shows writes nothing); accounts linked to "Chính tôi" stay
Công khai by default, the owner makes one Cá nhân by hand.

## Slice 3 — Follow decision log

### What the owner gets
On every account, the decision about following it — Đã follow, Không follow, Đang cân
nhắc, Đã unfollow — with a short history (each decision with its date), the reason and
where the account was seen (a post link or a few words). The account shows its current
decision, the list filters by it, and a new account can be saved together with its first
decision (the "Kiểm tra follow" flow, brief §6.3; the quick check itself is slice 4).

### Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `FollowDecision` | — (child of `Account`) | `account` (FK `Account`, CASCADE), `status` (`FollowStatus`), `decided_on` (date), `reason` (text ≤ 500), `seen_at` (text ≤ 500) | Ordered newest first: `decided_on`, then id |

- `FollowStatus` (Quyết định): Đã follow, Không follow, Đang cân nhắc, Đã unfollow. Any
  order is allowed (the owner may record "Đã unfollow" for an account first seen long
  ago); the history is what happened, not a workflow.
- The current decision is the newest one (latest date, then the latest added on that
  day). Computed from the history, never stored twice (one fact in one place).
- `decided_on` defaults to today (Vietnam time) and may be earlier, never later than
  today. `seen_at` (Nơi thấy) is free text: a post link or words ("nhóm Facebook…").
- A decision is a child record: it follows its account's sensitivity (privacy.md →
  Effective sensitivity), so a Cá nhân account's decisions never show in PUBLIC mode.

### Use cases (services)
- `add_decision(account_id, *, mode, now, status, decided_on, reason, seen_at)`: the
  account by mode (a hidden one is "not found"); texts NFC, trimmed, within size; each
  write stamps the account (sync sees it; it is the account's own history).
- `update_decision(decision_id, *, mode, now, changes)` (status, date, reason, place) and
  `remove_decision(decision_id, *, mode, now)`: to fix a mistake.
- `create_account(…, decision=None)`: an optional first decision saved in the same
  transaction, so "add an account and decide" is one step.

### Reads (selectors)
- `list_decisions(account_id, *, mode)`: the history, newest first, through
  `visible_children(owner="account")`; a hidden or trashed account is "not found".
- Every account row carries its current decision (status, date and reason, subqueries
  in the same query);
  `list_accounts(…, status)` filters by it ("accounts I decided not to follow").

### API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/accounts?status=followed` | Accounts by current decision (and the slice 2 filters) |
| GET | `/api/accounts/{id}/decisions` | The history |
| POST | `/api/accounts/{id}/decisions` | Add `{status, decided_on, reason, seen_at}` |
| PATCH | `/api/decisions/{id}` | Change one |
| DELETE | `/api/decisions/{id}` | Remove one |

`POST /api/accounts` accepts an optional `decision`; `AccountOut` gains `decision`
(`{status, decided_on}` or null).

Admin: the account page shows the history read-only and has fields for a new decision
(saved through the service when filled); a decision page lists, edits and removes them.

### Export
`accounts.md` gains Quyết định · Ngày · Lý do (the current decision only).

### Privacy notes
- Decisions are child records of their account (`visible_children`): no history, count
  or current status of a Cá nhân, NSFW or trashed account shows in PUBLIC mode.
- Reasons and places are the account's private text when the account is Cá nhân: the
  canary puts the marker in them; they are not in the search document (open question 6).
- Canary: decisions on Công khai and Cá nhân accounts (with the canary in reason and
  place), a trashed account with decisions; probes for every endpoint and the status
  filter.

### Tests (written first)
Statuses and free order; the current decision (dates, same day, after a removal);
dates (today by default in Vietnam time, earlier allowed, later refused); text limits;
an account created with its first decision; the status filter; hidden and trashed
accounts → 404 on every decision endpoint, ids by mode; property test (a decision shows
exactly when its account does); export columns; admin through services; canary.

### Deferred
- The quick check (slice 4); reminders to re-check "Đang cân nhắc" (not planned).

Decisions (owner, 2026-11-29): the four decisions in any order; a date (today by default,
earlier allowed, never later), a reason and a "Nơi thấy" of free text up to 500
characters; the newest decision is the current one, shown and filterable; a new account
may be saved with its first decision; history read-only on the account page with fields
for a new one, a decision page to fix or remove; the export shows the current decision,
date and reason; reasons and places are not searched.

## Slice 4 — Quick check

### What the owner gets
One box (the "Kiểm tra follow" flow, brief §6.3): paste what a post shows (a profile
link, an @handle, a platform id or a name) and see at once whether the account is
already in the vault and what was decided about it, as a badge (Đã follow, Không
follow, Đang cân nhắc, Đã unfollow). When nothing matches exactly, an "Thêm" form comes
filled from what was pasted: platform, handle or id or link, name, and the first
decision, saved in one step.

### Matching (selectors)
`check_account(text, *, mode, platform_id)` reads the pasted text once and tries, in
order, every reading that fits:
- **Link** (starts with `http://` or `https://`): the stored links compared after
  cleaning (lower-case host without `www.` or `m.`, no query, fragment or trailing
  slash, except a query key that names the account: `id` of Facebook's `profile.php` and
  of Pixiv's `member.php` stays, 2026-12-21); and a handle candidate from the path: the part that starts with "@", else the
  first part (`tiktok.com/@kenh_thu/video/1` → `kenh_thu`, `x.com/kenh/status/1` →
  `kenh`). The platform is guessed from the host for the seeded ones (open
  question 3) when none is chosen.
- **Id from a link** (only when the link's platform is known): that `id`, or an account
  part of digits only (`weibo.com/1234567890`). It is looked up as an id, and a digits
  part as a handle too, since the owner may have typed it there; it fills the id field.
- **Handle and id**: exact, case-insensitive, a leading "@" ignored; limited to the
  platform when one is chosen or guessed.
- **Name**: the shared dedup (`vault.find_duplicates`, kind `people.account`): exact and
  similar names.
Results are the visible accounts that match, at most 10, each with its name, platform,
handle, how it matched (link, handle, id, name, similar name), whether it is in the
trash, and its current decision. Exact matches come first.

### Privacy (the dedup rule, privacy.md → Dedup)
- In PUBLIC mode a match found only among hidden accounts (Cá nhân, NSFW, or one in the
  hidden trash) answers only the fixed texts: "Đã có trong mục riêng tư" for an exact
  match (link, handle, id or name) and "Có thể trùng với một mục riêng tư" for a
  similar name; never its id, name, platform, decision or which reading matched.
- The pasted text travels in a POST body only, is never logged, and the box has
  `autocomplete="off"`. The prefilled form echoes only what the owner pasted.
- A visible account in the trash is shown marked "Trong thùng rác", so the owner can
  restore it instead of adding it again.
- The exact flag answers only when the exact matches are hidden ones alone (as dedup),
  so it never tells about a hidden exact account beside a visible one. The similar flag
  follows dedup: it may appear beside a visible exact match, never beside a visible
  similar one.
- The flags concern hidden **accounts** only (a hidden person, story or film with the
  name raises none and keeps the "Thêm" form; `vault.find_duplicates(...,
  hidden_among=...)`, Phase 5 review). With a platform chosen, they concern that
  platform only; unlike dedup, whose flags cover every kind, trying platforms one by
  one narrows it down (inherent, accepted).
- A link Python cannot read (a full-width "／" from a share text) reads as plain text in
  the check and is refused when saved, so no stored link can make the check fail.
- A handle is read from a link's "@" part, else its first path part unless that is a
  path word (`user`, `u`, `channel`, `posts`…); short and video links name no handle.

### API
| Method | Path | Purpose |
|:---|:---|:---|
| POST | `/api/accounts/check` | `{text, platform?}` → `{matches, private_exact, private_similar, message, prefill}` |

`prefill` is present when nothing matches exactly: `{platform, handle, external_id, url,
name}` taken from the pasted text, for the create call (slice 2) with its first decision
(slice 3). An exact match among hidden accounts also leaves it out: the fixed text
already says one exists, so this tells nothing more, and the owner unlocks to see it
rather than adding a duplicate.

Admin (until the UI, Phase 9): a "Kiểm tra nhanh" page with the box, the results with
their badges and links to the accounts, and the prefilled "Thêm" form with decision
fields, posting through the services.

### Tests (written first)
Each reading (link cleaning, handle from a link, @handle, id, name exact and similar);
platform guess and the platform limit; order and the limit of 10; the badge (current
decision); trash marks; PUBLIC mode: hidden matches only as the fixed texts, with the
same answer whatever reading matched; prefill only without any exact match;
admin page through the services; canary: the check with every PRIVATE name, handle, id
and link.

### Deferred
- A platform's link patterns kept as data the owner can edit (for added platforms); a
  browser extension or share target to paste from (not planned).

Decisions (owner, 2026-11-30): one box for a link, @handle, id or name with an optional
platform; links cleaned, handle and id exact (case-insensitive), names exact and
similar, up to 10 results with the decision badge, exact first; the platform guessed
from the domain for the twelve seeded platforms; no exact visible match → a prefilled
"Thêm" form with decision fields; a "Kiểm tra nhanh" page in admin until the UI.

## Slice 5 — Credits and "Chuyển thể từ"

### What the owner gets
A story's authors and artists, a film's directors, screenwriters and cast are people in
the vault, not typed text: open a person and see every work they made or played in,
with the character they played; filter stories and films by a person. A film (a live
action, in the owner's sense) points to the story it was adapted from ("Chuyển thể
từ"); the story lists the films made from it; the film list filters "chuyển thể từ
truyện". The authors and cast typed so far become people in one step.

### Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Credit` (people) | — (links a work and a person) | `work` (FK `vault.Entry`, CASCADE), `person` (FK `Person`, CASCADE), `role` (`CreditRole`), `character` (text ≤ 100), `position` (small int) | Unique (work, person, role); ordered by role, then `position` |
| `Film.adapted_from` (film) | — (a field) | FK `vault.Entry`, SET_NULL, null | Always a story; one source per film |

- `CreditRole` (Vai trò): Tác giả, Họa sĩ (for a story); Đạo diễn, Biên kịch, Diễn viên
  (for a film); Khác (both). A role that does not fit the work's kind is refused.
  `character` (Nhân vật) only for Diễn viên. `position` keeps the order the owner gave
  (main cast first); a new credit goes last.
- `Credit` lives in `people` with `work` pointing at the work's entry, so `people` never
  imports `fiction` or `film`; the kinds a credit may point to and their roles are one
  table in `people` (a later `music` adds a line). `fiction` and `film` read credits
  through `people.selectors` (ADR-0005). Any person role may be credited ("Chính tôi"
  wrote a story, a friend acted in a short film).
- `adapted_from` is checked through `fiction.selectors` (a story this mode can see), so
  `film` never imports `fiction` models.
- `Work.creators_text` and `Film.cast_text` go away after the conversion below: one
  fact in one place.

### Use cases (services)
- `add_credit(work_id, *, mode, now, person_id, role, character, position=None)`,
  `update_credit(credit_id, …)` (role, character, position), `remove_credit(credit_id,
  …)`: work and person resolve by mode (a hidden one is "not found"); a credit has its
  own `rev` and leaves both ends alone, as relationships do ([sync.md](sync.md) → Slice 1). Allowed in PUBLIC mode:
  both ends are visible there, so the credit is too; but the order changes in PRIVATE
  mode only (Privacy notes).
- `credit_new_person(work_id, *, mode, now, name, role, character)`: the admin's "type a
  new name" path: a new Người sáng tác, then the credit, in one transaction. The new
  person is PRIVATE (an override) when the work is not PUBLIC, so a hidden 18+ story's
  author never appears in PUBLIC mode.
- `update_film(…, adapted_from=…)`: the source must be a story this mode sees. As with an
  account's person: compared with the source this mode sees; resending what is shown
  writes nothing; any other change needs PRIVATE mode, with the same answer whether a
  hidden source exists.

### Reads (selectors)
- `list_credits(work_id, *, mode)`: the work's credits whose both ends are visible and
  live (`visible_links(ends=("work", "person"))`), each with the person's id, primary
  name and role, sorted by role and position.
- `list_person_works(person_id, *, mode)`: the person's visible credits with each
  work's id, kind and primary name, newest work first.
- `credited_work_ids(person_id, *, mode)`: for the new `person` filter of
  `list_fiction` and `list_films`.
- `FilmOut.adapted_from` (`{id, name}` or null) only when the story is visible and live;
  `list_films(…, adapted)`: `true` = has a visible source. In PUBLIC mode a film whose
  source is hidden counts as not adapted: the link vanishes, and so does the filter hit.
- `list_film(…, source_id)`: the visible films made from a story (in `film`, which
  reads stories through `fiction.selectors`; `fiction` never imports `film`).
- Search: a work's search document loses the typed authors and cast and gains no person
  name (privacy.md → Derived data: a hidden person's name would ride on a PUBLIC
  story). Searching a name finds the person, who lists their works.

### API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/works/{id}/credits` | A story's or film's visible credits |
| POST | `/api/works/{id}/credits` | Add `{person, role, character, position}` |
| PATCH | `/api/credits/{id}` | Change `role`, `character`, `position` |
| DELETE | `/api/credits/{id}` | Remove |
| GET | `/api/people/{id}/works` | The person's visible works with their roles |
| GET | `/api/fiction?person=…`, `/api/film?person=…&adapted=true&source=…` | New list filters (`source`: the films made from a story) |

`PATCH /api/film/{id}` accepts `adapted_from`; `creators_text` and `cast_text` leave the
work schemas.

Admin: the story and film pages list their credits read-only with a "Thêm người
tham gia" link to the credit page with the work chosen; there a person is picked by
name or a new name typed, with the role, the character and the order. The credit page
edits and removes them. The film page picks its source story by
name. The person page lists their works. All through the services.

### Conversion (a data migration, owner approved)
Each work's `creators_text` (role Tác giả for a story, Đạo diễn for a film) and
`cast_text` (Diễn viên) is split on `,` `;` `、` `，` `/` and new lines; each name is
trimmed and NFC. A name links to an existing live person with that exact name (any of
their names, normalised) and the same visibility as the work (PUBLIC with PUBLIC, the
rest with the rest) when exactly one exists; otherwise a new Người sáng tác is made,
name language "Khác", with a PRIVATE override when the work is not PUBLIC. The migration
calls plain functions (`/migration-review`), is reversible (names joined back into the
text) and is tested forward and back. Then the two columns are dropped. A trashed
work counts as not PUBLIC; one person is made per name and visibility in a run (two
namesakes already there: neither is chosen). New people get their name-index and search
rows, and each converted work's search document is rewritten without the typed names.

### Export
`fiction.md`: "Tác giả" lists the visible credits ("Tên"; other roles "Tên (Họa sĩ)").
`film.md`: "Đạo diễn", "Diễn viên" ("Tên (vai X)"), "Người tham gia khác" ("Tên
(Biên kịch)") and "Chuyển thể từ". In a
`-all` file, "Riêng tư" also marks a row that names a non-PUBLIC person or source, as
accounts do.

### Privacy notes
- A credit and a source are links between two entries (privacy.md → Derived data):
  shown, counted, filtered and exported only when both ends are visible and live; a
  hidden end leaves no name, count or placeholder.
- `character` is the credit's own text, with the most restrictive sensitivity of its
  two ends; the canary puts the marker in it.
- A position is a rank among the credits this mode sees (1, 2, 3…), read and written:
  a gap would tell PUBLIC mode a hidden credit exists. A new credit goes after the last
  one this mode sees; resending the rank shown writes nothing; any other place, new or
  moved, needs PRIVATE mode (PUBLIC mode cannot see the hidden credits it would pass),
  which numbers the work's credits again in the new order.
- Purging a work or a person removes its credits; purging a story clears its films'
  source (as for relationships and account persons, owner 2026-11-27).
- Canary: credits public–public, PUBLIC work–PRIVATE person, PRIVATE work–PUBLIC person,
  one with a trashed end; a PUBLIC film adapted from a PRIVATE story and one from a
  trashed story; probes for every endpoint, the `person` and `adapted` filters and the
  writes.

### Tests (written first)
Roles per kind; unique credit; order; ends by mode and its own rev; the new-person
path and its sensitivity; the source rules (a story only, PRIVATE-mode change, resend
writes nothing); `visible_links` for credits (property test); the `person` and `adapted`
filters in both modes; the conversion (splitting, matching, sensitivity, reverse);
hidden and trashed → 404 on every endpoint; export columns; admin through services;
canary.

### Deferred
- A person's photo (media, Phase 7); credits for other modules (`music`, Phase 10); a
  film adapted from several stories, or from another film (not planned).

Decisions (owner, 2026-11-30): credits are links from a work to a person with a role,
a character (actors only) and the owner's order; roles Tác giả, Họa sĩ, Khác for a
story and Đạo diễn, Biên kịch, Diễn viên, Khác for a film; the typed authors and cast
converted into people by a reversible data migration, then the two text columns
dropped; a person created from a work that is not PUBLIC is PRIVATE; one source story
per film; search finds the person, no longer the work by its author's name.
