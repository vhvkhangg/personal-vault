# Chapters, episodes, stages and summaries

What a story and a film are made of and what the owner keeps about each piece. Built on `Work` ([vault.md](vault.md) → Phase 3 — `Work`),
[fiction.md](fiction.md) and [film.md](film.md), for both. Status: [PROGRESS.md](../PROGRESS.md).

## Purpose
Remember where the good parts are and what happens in a story or film, so that the owner can look for ideas for their own writing.
**Never the text of a chapter or an episode itself** (owner, 2026-12-27). The app never writes to Ideaverse.

## How the owner uses it
1. *Reading on.* "Kiếm Mộng Giang Hồ" has Số chương `120`. "Tiến độ" is a list to choose from: "Chưa chọn", Chương 1 … Chương 120. The owner picks "Chương 15"
   and saves. The next evening: button "Sang chương tiếp theo" → "Tiến độ: Chương 16.".
2. *A story whose number of chapters is not known.* Số chương is empty, so "Tiến độ" is typed: `15`, `15.5` or `Ngoại truyện 2`.
3. *Something good happens.* On the story's page: "Thêm chương" → Loại "Chương", Số `12`, Tên "Đại chiến Hắc Phong", tick "Có đoạn hay", Ghi chú "Cảnh đấu kiếm trong mưa".
   Back on the story, right below "Nhận xét": "Chương 12 · Đại chiến Hắc Phong: Cảnh đấu kiếm trong mưa".
4. *A side chapter.* "Thêm chương" → "Chương" `15.5`, or "Ngoại truyện" `1`. Both can now be chosen in "Tiến độ", 15.5 between 15 and 16, the side stories after the last chapter.
5. *A story whose volumes each start at chapter 1 again.* "Số chương từng quyển" `12, 10, 15`. "Số chương" becomes 37 by itself and "Tiến độ" offers "Quyển 1, chương 1" … "Quyển 3, chương 15". From
   "Quyển 1, chương 12" the button leads to "Quyển 2, chương 1". When volume 4 is out: `12, 10, 15, 8`.
6. *Summaries by an AI.* On the story's page: "Tóm tắt bằng AI", "Từng chương". The page shows a text with the story's name and the headings of chapters 1 to 20. The owner gives it with those chapters to an AI chat, copies the
   answer back into "Dán câu trả lời của AI" and presses "Xem trước": "Giai đoạn “Đại hội tông môn”: Mới", "Chương 1: Mới", "Chương 2: Thay" with the old text beside the new one. "Nhập" → "Đã nhập 21 mục.".
   The page then offers chapters 21 to 40. At the end: "Cả truyện" gives a text that holds every chapter's summary and asks for the whole one, the ideas and the stages; the AI reads no chapter again.

## Data
**On `Work`** (stories and films): `summary` ("Tóm tắt", the whole work), `ideas` ("Ý tưởng để học"): plain text, no limit, trimmed, NFC, like `review`.

**`WorkPart`** (abstract, in `vault`, Pattern: Template Method, as `Work`): what a chapter and an episode share.

| Field | Type | Label |
|:---|:---|:---|
| `title` | text ≤ 200 on one line (a line break becomes a space), "" | Tên chương / Tên tập |
| `marked` | bool | Có đoạn hay |
| `note` | text, "" | Ghi chú |
| `summary` | text, "" | Tóm tắt |
| `rev` | UUID | its own sync record |

| Model | Own fields | Rules in the database |
|:---|:---|:---|
| `fiction.Chapter` | `story` FK CASCADE, `volume` (small int, 0 = none), `kind` (`chapter` Chương, `extra` Ngoại truyện), `number` (decimal 0–99999.99, two places) | unique (story, volume, kind, number) |
| `film.Episode` | as today: `film`, `season`, `number` | unique (film, season, number) |
| `vault.WorkArc` ("Giai đoạn") | `entry` FK CASCADE, `name` ≤ 200, `normalized`, `first_group`, `first`, `last_group`, `last` (group = volume or season, 0 = none; number a decimal or null), `summary`, `rev` | unique (entry, normalized); (first_group, first) ≤ (last_group, last) |

`Fiction`: `chapter_count` stays, now 0–20 000 (the list it makes must fit a page); new `volume_chapters` ("Số chương từng quyển", text `12, 10, 15`, "" = the numbers run on through the whole story). `progress` (text) becomes `progress_volume` (0 = none), `progress_kind`, `progress_number`, the last two both or none. No real data, so old texts are dropped, not read.

**Why each piece is its own record**, not a row inside its story as episodes were: a story with 1,000 summaries is about 1 MB (estimate) and would be sent whole at every "Sang chương tiếp theo", and a note on
chapter 3 here with one on chapter 5 there would be a conflict where one whole list is lost. Episodes move too, so both share one code. The bundle format version stays; the other machine updates the app first (existing check).

**Looked at** (2026-12-28): Kavita keeps chapters as rows with a smallest and largest number, partial numbers (4.5), a "special" flag, a title and a summary; Komga keeps the shown number and a sort number. Taken: the decimal number and a kind for
side stories. Not taken: a free sort number (one more thing to fill in); a row per plain chapter (below).

## Rules
**The list of chapters** is worked out, never stored: Chương 1 … `chapter_count`, or with `volume_chapters` each volume's 1 … its number, together with every `Chapter` row. A row exists only for a chapter the
owner says something about, or one the count does not make (15.5, 0, a side story, one past the count). Order: by volume, in it chapters by number, then its side stories; side stories without a volume last.

**Volumes** are for numbers that start again (owner, 2026-12-28: some stories do, some do not). At most 500, each 0–20 000 (0 = not known yet), 20 000 in all. While `volume_chapters` stands, `chapter_count` is its sum, set by
the service; changing the count alone is refused. Emptying it keeps the count. A story in volumes whose numbers run on needs none; a volume can be written as a stage.

**Progress**
- Says where the owner is; it is a place, not a link: removing a chapter's row or lowering the count never changes it.
- Chosen from the list when `chapter_count` is known (more than 0); a value outside the list stays and is shown among the choices. Typed while it is not, even when some chapters have a row: a note on chapter 12 must not stop the owner at 12.
- Read as `15`, `15.5`, `Chương 15`, `Ngoại truyện 2`, `Extra 2`, each also after a volume: `Quyển 3 chương 2`, `Quyển 3, 2` (any case). Shown as "Chương 15.5", "Ngoại truyện 2", "Quyển 3, chương 2", "Quyển 3, ngoại truyện 1".
- "Sang chương tiếp theo": the next place of the list after the current one, the first when nothing is chosen. Where the number of chapters is not known (no count, a volume of 0), the list goes on by whole numbers without an end, with the rows between
  them: 15 → 15.5 when it has a row → 16; `Chương 1` at the start. Side stories always come from rows only; after the last one typed without a row, the next whole number of the same kind. At the end of a known list: refused.
- Never changes the status, a run or the rating, nor they it.

**Mark and note**
- A note always has the mark: writing one sets "Có đoạn hay" by itself; taking the mark off while a note stands is refused. A mark without a note is fine.
- "Nhận xét" is the general note. The marked ones show right below it, in order: "{Chương 12} · {tên}: {ghi chú}", without the parts that are empty.

**Stages.** A name and, when known, from–to, each end written like a progress: `40`, `Quyển 3 chương 2`, `Quyển 3`; for a film `Mùa 1 tập 4`, `Mùa 1` (`4` alone means season 1). An "Đến" that names no volume or season takes the one of "Từ", and a bare number its kind too:
`Mùa 2 tập 4` to `9` is season 2, `Quyển 3` to `5` is volume 5. Both ends or none, both with a number or both without; no side stories. A name is one line, like a chapter's; a film's numbers are whole, 1–32,767. Stages may overlap and leave gaps. Order: by start, those without one last; ties by name. The range is a place, not a link: no chapter or episode has to exist, and removing one changes nothing.
Shown (and in the AI's text with " - " for " → "): `chương 40 → 62`, one place `chương 40`; inside one volume `quyển 3, chương 2 → 8`; across `quyển 3, chương 2 → quyển 4, chương 1`; whole ones `quyển 3`, `quyển 3 → 4`; a film the same with `mùa` and `tập`.

**Every write** goes through a service with the outbox; one that changes nothing writes nothing. A chapter, episode or stage has no trash: deleting is for good, after the usual confirmation page, and an older version can be looked up in "Bản cũ".

## Services, reads, API
- `vault.services`: `clean_part`, `add_arc`, `update_arc`, `remove_arc`. `fiction.services`: `add_chapter`, `update_chapter`, `remove_chapter`, `next_chapter`. `film.services`: `add_episodes` (as today), `update_episode` (all fields, the season and number too), `remove_episode`.
- Selectors, each with `mode`: `list_chapters`, `get_chapter`, `chapter_choices`, `list_episodes`, `get_episode`, `list_arcs`, `get_arc`.

| Method | Path | Purpose |
|:---|:---|:---|
| GET, POST | `/api/fiction/{id}/chapters` | The rows in order; add one |
| PATCH, DELETE | `/api/chapters/{chapter_id}` | Change, remove |
| POST | `/api/fiction/{id}/next-chapter` | Move the progress on; answers the story |
| PATCH | `/api/episodes/{episode_id}` | `title`, `season`, `number`, `marked`, `note`, `summary` |
| GET, POST | `/api/entries/{id}/arcs` | The stages; add one |
| PATCH, DELETE | `/api/arcs/{arc_id}` | Change, remove |

A story answers `volume_chapters` as a list of numbers, `progress` as `{volume, kind, number}` or null, and `progress_text`; a story and a film answer `summary` and `ideas`. No volume is null. A stage answers `first` and `last` as `{group, number}`, null when it has no range, and `range_text`: a whole volume or season has `number` null, no volume `group` null; both null, or a film without `group`, is refused.

## Admin
- Story and film page, in this order after "Nhận xét": "Chương hay" / "Tập hay" (read-only lines, each a link; "—" when none), "Tóm tắt", "Ý tưởng để học", "Giai đoạn" (lines "Đại hội tông môn (chương 40 → 62)", links, "Thêm giai đoạn").
- "Các chương": "120 chương · 8 có ghi chép" (chapters with a name, a mark, a note or a summary; left out when none; volumes first: "3 quyển · 37 chương"; no count: the number of rows; nothing at all: "Chưa có chương nào") with the links "Xem" (the list of this story) and "Thêm chương". Films: "Mùa 1: 12 tập" as today, with "Xem" and "Thêm tập".
- "Thêm tập" adds a range: Phim, Mùa (`1`), Từ tập, Đến tập (empty: only one). What the film already has is skipped: "Đã thêm 12 tập." Name, mark, note and summary are written on the episode's own page afterwards. Seasons read "Mùa 1: 12 tập · 2 có ghi chép".
- A chapter, episode or stage has its own page; saving or deleting leads back to the story or film. Their lists have the filters "có đoạn hay" and the work it was opened from.

| Where | Help |
|:---|:---|
| Tiến độ, chosen | Chưa thấy chương cần chọn, ví dụ 15.5? Bấm “Thêm chương” trước. |
| Tiến độ, typed | Ví dụ: 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2. Điền Số chương thì chọn được từ danh sách. |
| Số chương | Ví dụ: 120. Để trống nếu chưa biết. |
| Số chương từng quyển | Chỉ điền khi mỗi quyển đếm lại từ chương 1. Ví dụ: 12, 10, 15 (quyển 1 có 12 chương). Chưa rõ quyển nào thì ghi 0. |
| Quyển (chapter) | Để trống nếu truyện đếm chương một mạch. |
| Số (chapter) | Ví dụ: 12 hoặc 15.5. |
| Đến tập | Ví dụ: 12. Để trống nếu chỉ thêm một tập. |
| Có đoạn hay | Tick khi chương này có đoạn đáng nhớ. Viết ghi chú thì app tự tick. ("tập này" for an episode) |
| Ghi chú | Vì sao đáng nhớ. Hiện ngay dưới Nhận xét của truyện. ("của phim") |
| Tóm tắt (work) | Cả câu chuyện, kể cả kết. |
| Ý tưởng để học | Ví dụ: cách dựng thế giới, nhân vật, xung đột, bất ngờ. |
| Tên giai đoạn | Một sự kiện hoặc một chặng, ví dụ: Đại hội tông môn. |
| Từ, Đến (story) | Ví dụ: 40, Quyển 3 chương 2 hoặc Quyển 3. Để trống nếu không rõ. |
| Từ, Đến (film) | Ví dụ: Mùa 1 tập 4 hoặc Mùa 1. Để trống nếu không rõ. |

| When | Message |
|:---|:---|
| Progress cannot be read | Tiến độ ghi như 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2. |
| Next at the end | Đang ở chương cuối trong danh sách. Truyện ra thêm thì sửa số chương rồi bấm lại. |
| Chapter count | Số chương từ 0 đến 20.000. |
| Chapters of each volume | Số chương từng quyển ghi như 12, 10, 15; tối đa 500 quyển và 20.000 chương. |
| Count changed alone | Truyện đang chia quyển: sửa ở ô Số chương từng quyển. |
| Volume | Quyển từ 1 đến 500, hoặc để trống. |
| Chapter number | Số chương ghi như 12 hoặc 15.5, từ 0 đến 99999.99. |
| Chapter there already | Truyện đã có ghi chép cho chương này. Mở nó trong “Các chương” để sửa. |
| Episode there already | Phim đã có tập này trong mùa này. |
| Nothing new in the range | Phim đã có các tập này rồi. |
| Range refused | Mùa và số tập bắt đầu từ 1; tập đầu không lớn hơn tập cuối; mỗi lần thêm tối đa 500 tập. |
| Title too long | Tên tối đa 200 ký tự. |
| Mark off with a note | Chương này đang có ghi chú. Xóa ghi chú trước rồi bỏ tick. ("Tập này") |
| Stage name | Tên giai đoạn cần có chữ hoặc số, tối đa 200 ký tự. |
| Stage there already | Đã có giai đoạn tên này. |
| Stage range (story) | Từ và Đến ghi như 40, Quyển 3 chương 2 hoặc Quyển 3; ghi cả hai, cùng một kiểu, chỗ đầu không sau chỗ cuối; hoặc để trống cả hai. |
| Stage range (film) | Từ và Đến ghi như Mùa 1 tập 4 hoặc Mùa 1; ghi cả hai, cùng một kiểu, chỗ đầu không sau chỗ cuối; hoặc để trống cả hai. |

## Summaries with an AI
**One page per work**, "Tóm tắt bằng AI" (link on its page), three boxes:
1. *Đưa cho AI*, one of two, and the text to copy with "Chép" (then "Đã chép"; when the browser refuses, the whole text is selected and the button says "Bấm Ctrl+C để chép"), also "Tải file" (`tom-tat.md`, never a title in the name; `tom-tat-nsfw.md` for an NSFW work, box 3 `tom-tat-da-co.md` and `tom-tat-da-co-nsfw.md`):
   - "Từng chương" ("Từng tập"): "Từ", "Đến", typed like a progress (`1`, `Quyển 3 chương 2`, `Mùa 1 tập 4`), first filled from the first one without a summary to the 20th from there (films: the first season with such episodes, up to 200 of them from the first without a summary). At most 200 at once.
     Everything of the list between the two, side stories too; where the number of chapters is not known, every whole number between them (then first filled with 20 from the first number without a summary: 1 to 20, later 21 to 40). A film: the episodes it has.
     Help: "Chương dài khoảng 10.000 từ thì nên 10 chương một lần; chương ngắn khoảng 1.000 từ thì 50 cũng được." (the owner's chapters have 1,000 to 10,000 words, 2026-12-28.)
   - "Cả truyện" ("Cả phim"): the text also holds the summaries of all chapters written so far, above the headings, for the AI to read. It is chosen first when the number of chapters is known and none lacks a summary, or when a film has no episodes; a story whose number (or a volume's) is not known starts with "Từng chương".
2. *Nhập*: "Dán câu trả lời của AI", or a `.md` file; "Xem trước".
3. *Xuất*: "Tải tóm tắt đang có": the same format with everything written so far, which can be read back in (up to the limits below; longer ones are cut into parts, each with the `# ` line).

**Two texts, because a part cannot tell the whole**: an AI given chapters 21 to 40 would write a "whole" summary of those and replace the right one. So "Từng chương" has the sections "Giai đoạn" and "Từng chương" only, and
"Cả truyện" has "Tóm tắt toàn bộ", "Ý tưởng để học" and "Giai đoạn". Reading takes any section from either.

**The text**, both together (a story; a film says "phim", its last section is "## Từng tập" with "### Mùa 1 tập 3: Tên", left out when it has no episodes, and a stage reads "(mùa 1, tập 4 - 9)"; the example stage of a story in volumes "(quyển 1, chương 1 - 20)"):
```markdown
Bạn hãy tóm tắt truyện dưới đây bằng tiếng Việt, theo đúng các tiêu đề có sẵn.
- Kể cả tình tiết quan trọng và kết truyện. Chỉ viết điều có trong truyện; không biết thì để trống mục đó.
- Mỗi chương khoảng 100 đến 200 từ. (only "Từng chương")
- Giai đoạn là một sự kiện hoặc một chặng của truyện. Thay dòng mẫu “Tên giai đoạn” bằng tên và khoảng chương thật, có bao nhiêu giai đoạn thì ghi bấy nhiêu dòng.
- Giữ nguyên các dòng khác bắt đầu bằng #. Trả lời bằng một khối markdown, không thêm lời ngoài.

# Kiếm Mộng Giang Hồ
Tên khác: 剑梦江湖 · Tác giả: Lâm Vân

## Tóm tắt toàn bộ

## Ý tưởng để học
### Thế giới
### Nhân vật
### Xung đột
### Bất ngờ

## Giai đoạn
### Tên giai đoạn (chương 1 - 20)

## Từng chương
### Chương 1
### Chương 2
```

**Reading it**
- Everything above the first line starting with `# ` or `## ` is skipped (the summaries given for "Cả truyện" stand there, as "Chương 1: …" lines). So is the first line with text below the `# ` one when it starts with "Tên khác:", "Tác giả:" or "Đạo diễn:", and a closing ``` at the very end when an opening one stood in the part above. Section names in any case; sections in any order; a section may be missing.
- **Nothing written is lost without a word**: text outside an item, a `# ` line further down, a heading that could mean two things: an error with its line. An item is the same twice by what it means ("Chương 1" and "chương 01"; stage names as names are compared).
- **The app's own texts come back as they went out**: a line of a summary or of the ideas that would read as a heading (`# `, `## `, `### `; in the ideas the first two, and a `### ` with no text under it) is written with a `\` before it, one that already has `\` there gets one more, and reading takes one off. The same in the part above. A stage without a range whose name ends in brackets or looks like a chapter is written with `()` after it, and an empty `()` reads as no range.
- **What is empty or missing changes nothing**: an import only adds and replaces, never clears. So a long story comes in several answers.
- "Ý tưởng để học" is one text; its `###` headings stay in it, those without text left out. Deeper headings (`####`) are text everywhere.
  In "Tóm tắt toàn bộ" and "Giai đoạn" a `### ` line that looks like a chapter or an episode ("Chương 1: …", "Tập 3"; not a bare number) is an error: its section line was left out. Any other is text there, a stage here.
- With volumes the lines read "### Quyển 3, chương 2: Tên". "### Chương 12: Tên" gives chapter 12 a summary, and its name when one is written. A chapter without a row, or an episode the film does not have, is added. The untouched example "Tên giai đoạn (chương 1 - 20)" has no text, so it changes nothing.
  In a story in volumes a chapter without one is refused, unless it has a row (side stories need no volume); so is an episode without its season ("### Tập 3"), never taken as season 1.
- A stage is matched by name (as names are compared): the same name replaces its text, and its range when one is written; another name adds a stage. Marks and notes are the owner's and never in the text.

**Preview**: one line per item that has text, "Thay" first, then "Mới", then "Giống" (nothing to do, no box): Nhập (tick) · Mục · Tình trạng · Đang có · Trong file. A line compares and shows everything the text says of the item, a chapter's name and a stage's range too: what the text leaves out stays. "Giống": nothing would change; "Mới": the item is not there yet, or every field that would change is empty now (an episode without a summary); else "Thay". "Mới" and "Thay" start ticked. Above: "{n} mới · {n} thay · {n} giống."
A name in the `#` line that is none of the work's names: "Bài này ghi tên “{X}”. Kiểm tra lại có đúng truyện không." ("phim"; does not block). "Nhập" checks everything again; what changed meanwhile shows a new preview and writes nothing. One transaction, and the work's index is rebuilt once.
The waiting text belongs to one work and to the mode it was read in: under another work's address, or once the PIN has run out (for any work), there is no waiting text and nothing of it shows; what a line would replace is checked by its `rev`.

| When | Message |
|:---|:---|
| "Từ", "Đến" cannot be read, or the wrong way round | Từ và Đến ghi như 1 và 20, hoặc Quyển 3 chương 1 và Quyển 3 chương 15; chỗ đầu không sau chỗ cuối. (film: Mùa 1 tập 1 và Mùa 1 tập 12) |
| More than 200, or none | Chọn từ 1 đến 200 chương một lần. ("tập") |
| Nothing pasted, no file | Dán câu trả lời của AI hoặc chọn một file .md. |
| Both | Chỉ dán chữ hoặc chọn file, không làm cả hai. |
| Too large | Bài quá lớn. Tối đa 2 MB mỗi lần. |
| Several files, or not `.md` | Chỉ nhận một file .md. |
| Not UTF-8, waiting text gone, nothing ticked, cancelled | as in [portability.md](portability.md) |
| More than 1,000 items | Bài có quá 1.000 mục. Chia thành nhiều phần, mỗi phần giữ dòng “# …” ở đầu. |
| Text outside an item | Dòng {n}: đoạn này chưa thuộc mục nào. Đặt nó dưới một dòng “## …” hoặc “### …”. |
| A `# ` line further down | Dòng {n}: dòng tên “# …” chỉ ở đầu bài. Mỗi lần nhập một truyện. ("phim") |
| A chapter under "Tóm tắt toàn bộ" or "Giai đoạn" | Dòng {n}: “### {X}” phải nằm dưới dòng “## Từng chương”. (film: “## Từng tập”) |
| Errors that came after the preview | Bài có lỗi. Sửa lỗi rồi xem trước lại. |
| Chapter without its volume | Dòng {n}: truyện đang chia quyển, ghi cả quyển, ví dụ “### Quyển 3, chương 2”. |
| No section found | Không thấy mục nào của mẫu. Bài cần giữ các dòng như “## Tóm tắt toàn bộ”. |
| Unknown `##` line | Dòng {n}: không có mục “{X}”. Các mục: Tóm tắt toàn bộ, Ý tưởng để học, Giai đoạn, Từng chương (film: Từng tập). |
| Bad chapter line | Dòng {n}: ghi như “### Chương 12: Tên” hoặc “### Ngoại truyện 1”. (film: “### Mùa 1 tập 3: Tên”) |
| Bad stage line | Dòng {n}: ghi như “### Đại hội tông môn (chương 40 - 62)”. (film: “(mùa 1, tập 4 - 9)”) |
| The same item twice | Dòng {n}: “{X}” có hai lần. |
| Everything is the same | Mọi mục đều giống bản đang có, không có gì để nhập. |
| Written | Đã nhập {n} mục. |

Any error: nothing can be imported until the text is corrected; the pasted text stays in its box.

## Where it all goes
- **Search**: names, notes and summaries of chapters, episodes and stages, `summary` and `ideas` join the work's search document (owner, 2026-12-27: plain words search everything), rebuilt also when a piece arrives by sync.
- **Assistant**: `summary`, `ideas`, stages and the notes of marked ones join the work's text. The summary of each chapter waits for the assistant's own step.
- **Table export**: "Tiến độ" reads "Chương 15.5"; no new column (summaries have their own file). **Table import**: "Tiến độ" read as above; "Số chương" 0–20 000.
- **Bản cũ**: a piece is named with its work ("Kiếm Mộng Giang Hồ – Chương 12"). What went with a purged work is counted on its page, as pictures are.
- **Sync**: the same chapter or stage added on both machines before they sync is a clash, held as any other (`sync.md`). Records `fiction.chapter`, `film.episode`, `vault.workarc` ("Chương", "Tập", "Giai đoạn"); progress kind and number are one choice, and so are a stage's season, first and last. Two chapters that swapped their numbers there are held here until the owner gives one of them another number here, as two tags that swap names are. The same episodes added to a film on both machines before they sync are one clash each.

## Privacy
Every piece is hidden with its story or film (`visible_children`): in PUBLIC mode one of an NSFW work answers 404 like a missing one, in every read, write, search, count, list, export and import page. The AI page of an NSFW work needs the PIN; nothing is sent anywhere by the app, the owner copies.
Known limit, as for pictures and credits: a note written there while the work was NSFW, and the mark taken off here before the two sync, shows with the work, which is what taking the mark off means.
Addresses hold ids only; the pasted text is a POST body and waits in the session as an import file does (30 minutes); logs carry ids and counts. An NSFW author or director of a normal work is left out of the text and the files in both modes, as in every normal export ([privacy.md](../privacy.md)). The canary gains a chapter, an episode and a stage of each kind of work, with the canary in every text.

## Slices
1. **Chapters, episodes, progress**: volumes, `WorkPart`, `Chapter`, `Episode` as its own record, marks and notes, `summary` of a piece, progress, next. 2. **Summaries and stages** on the work. 3. **Summaries with an AI.**

## Not included
Names of volumes; progress of a film; a trash for pieces; changing other fields of an entry from a file; marks or notes suggested by the AI; buttons without a page load (Phase 9).

Decisions (owner, 2026-12-28): the spec as written; volumes for stories that count from 1 again in each; "Thay" starts ticked; films have ideas too; deleting a chapter's record, an episode or a stage is for good; the typed
progress goes, and chapters, episodes and stages are sync records of their own. Chapters have 1,000 to 10,000 words, so 20 at once by default and the whole from the parts.
