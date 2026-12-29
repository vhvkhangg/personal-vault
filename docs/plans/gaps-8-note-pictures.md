# Plan: pictures in the text of a note

**Goal**: a picture of the note stands between two paragraphs on "Xem trình bày"; the note's page shows its pictures, each with a code to paste.
Spec, read first: `docs/modules/small-gaps.md` → How the owner uses it (5), 2. Notes → "Pictures in the text", Texts (Nội dung, the last sentence), Privacy. No model, no migration, no dependency. After `gaps-7-note-links.md`.

## Code
- The code is `![chú thích](anh:<last 12 characters of the picture's id>)`, twelve of `0-9a-f` in any case.
- `shared/markdown/render.py`: `render_page` takes `pictures: Mapping[str, Picture] | None` (`Picture`: address, address of the whole picture, caption). None (the Reader): nothing changes, `anh:` is a remote picture as today. Given: an image whose address is `anh:<code>` becomes
  `<a href="{whole}" target="_blank"><img src="{small}" alt="…" loading="lazy"></a>` with the caption under it, all in one `<span class="note-image">` (it stands in a paragraph). Caption: the text in the brackets, else the picture's own; none: no caption line. A code that is not in the mapping: "Ảnh này không còn."; another address: "Ảnh ngoài app, không tải." (the text from plan 7).
- `sanitize.py`: `sanitize_html(html, *, pictures=frozenset())`: `img` (`src`, `alt`, `loading`) is allowed only when `src` is one of these exact addresses, the link around it likewise. So a hand-written `<img src="/api/media/…">` of another entry, or `https:`, `data:`, `//host`, is removed, and the Reader still allows no `img` at all.
- `knowledge/page.py`: the mapping from `media.selectors.list_media(note, mode=…)`, live pictures of this note only; two pictures with the same last twelve: the first in the page's order. The addresses by the same helper as the place's page (`api_address`), never built by hand. A missing or damaged file is not checked here.
- `media`: the box "Ảnh" of a place's page (`location/admin.py` `photos`) moves to one function that places and notes share, with an extra line per picture that the caller gives; the place's HTML does not change. `location` and `knowledge` may import only `services` and `selectors` of `media`: put it where that rule and the architecture test allow it.
- `knowledge/admin.py`: the box "Ảnh" on the edit page with "Thêm ảnh" (comes back to the note, as for a place). Under each picture the code in a read-only box and the button "Chép mã chèn", which says "Đã chép." (`portability/copy.js` does this already: move it to `vault/static` and use it in both). The caption goes into the brackets with `[`, `]` and `\` escaped. On the add page of a note: "Lưu ghi chú trước, rồi thêm ảnh ở đây."
  Help of Nội dung: the spec's last sentence, "Chèn ảnh: thêm ảnh trước, rồi bấm “Chép mã chèn”."
- Moving a picture to the trash: a registry in `media` (kind of entry → `Callable[[Media], bool]`, Pattern: Registry); `knowledge` answers from the text (parsed, so a code inside a code block does not count). On the question page, for one and for several: "Ảnh này đang nằm trong nội dung ghi chú." under that picture. It does not refuse. The Thùng rác's own delete says nothing: the picture is off the page by then.

## Tests first
- `backend/tests/test_reader_render.py`: a code found, upper case, unknown, too short, with a title (`"…"`), twice; in a list, a table cell, a callout, inside a link; own text and own caption with `<`, `"`, `]`; without `pictures` the output is the same as before, for `anh:` too.
- Sanitising: each address above as raw HTML; `onerror`, `srcset`, `style` on `img`; a right address with `?x` or in other case is removed.
- `knowledge/tests`: a picture of another note or of a story by its code → "Ảnh này không còn."; an NSFW story's code the same, byte for byte; in the trash → not there any more, restored → back; the edit page's box, the pasted code of a caption with brackets reads back to the picture; 50 pictures: fixed number of queries.
- Media: the sentence on both question pages, only for a picture that is in the text; a code in a code block does not count.
- The place's page: same HTML as before.
- `test_architecture.py`, `test_owner_text.py`; canary probes for the page with pictures.

## Checks to run
`backend/apps/{knowledge,media,location,reader,portability}/tests`, `backend/tests/test_reader_*.py`, `test_architecture.py`, `test_owner_text.py`; the canary scan with `-k "note or media or reader or place"`; the light `check.py` steps.

## Done when
Walk-through 5 of the spec works in the admin with a pasted code. A behaviour the spec leaves open: stop and report.
