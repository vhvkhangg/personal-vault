# People (`people`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 4 builds this module in
slices ([roadmap.md](../roadmap.md) → Phase 4); this file holds slice 1 now and grows
with each slice: accounts and platforms (2), the follow log (3), the quick check (4),
creators and cast of works as Person links (5).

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
  both persons resolve by mode (a hidden one is "not found"); each write gives both
  persons a new `rev`, so sync sees it on either side, but no new `updated_at` (the
  other end may be hidden; a moved date would show that something happened).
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
one order, duplicates refused, both ends by mode, a new rev for both); `visible_links`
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
