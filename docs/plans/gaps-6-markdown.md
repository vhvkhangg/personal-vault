# Plan: highlights, tasks and footnotes in the shared Markdown renderer

**Goal**: `==chữ==`, `- [ ]` / `- [x]` and footnotes are laid out, first seen in the Reader; the notes' page (next plan) uses the same renderer.
Spec, read first: `docs/modules/reader.md` → Rendering (the three rows of the table, Allow-list) and `docs/modules/small-gaps.md` → 2. Notes (the table, "Highlights, tasks and footnotes are new…"). No model, no migration, no dependency (`mdit_py_plugins.footnote` is installed). Nothing of `knowledge` in this plan.

## Code (`backend/shared/markdown/`)
- One parser for the index, the page and the assistant's sections: all three rules go into `configure_markdown`, so `parse_page`, `render_page` and `page_sections` see the same tokens and number links and headings the same way.
- **Highlight**: new `marks.py`, an inline rule for `==…==` built like markdown-it's strikethrough (pairs of delimiters, so `**`, links and wikilinks inside it work) → `mark_open` / `mark_close`, tag `mark`. Not inside code or math; not across a line break; `== a ==` with a space just inside, `====` and one lone `==` stay text; a line of `===` under a text stays a heading.
- **Tasks**: a small core rule of our own instead of `tasklists_plugin` (that one makes `<input>`, which the allow-list removes, and shifts the offsets that give a link its line): in the first paragraph of a list item whose first child is a text that starts with `[ ] `, `[x] ` or `[X] `, that marker becomes `☐ ` or `☑ `. Only that child's text changes, not `inline.content`. So the assistant reads it too.
- **Footnotes**: `footnote_plugin` as it comes (definitions at the end, inline ones too).
  - A link in a footnote is a link of the page, also in an inline one: the plugin leaves its token without `map`, so give it one, and the link's line is the line it is written on.
  - A definition nobody refers to is left out, as in Obsidian, its links too.
  - The rendered classes and ids are the plugin's. Repeated references get their own id (`fnref1:1`).
- `sanitize.py`: tag `section`; `class` on `section`, `sup`, `li`, only `footnotes`, `footnotes-list` (on `ol`), `footnote-item`, `footnote-ref`, `footnote-backref`; `id` on `li` and `a` only when it is `fn` or `fnref` + digits, with `:digits` behind `fnref`. A heading keeps only `h-<digits>`, and `li` / `a` never get that form.
- `reader.css`: footnotes smaller, with a line above. In the hover preview (`preview.js`) a footnote must not send the open page to its own footnote of the same number: look at what the preview does with links inside it, and drop the ids there if needed.
- `sections.py`: a footnote's text goes to the last section, after its own text; the mark of the reference is not in the text; highlighted text is read as text.

## Tests first (`backend/tests/test_reader_markdown.py`, `test_reader_render.py`, `test_markdown_sections.py`)
- Highlight: alone, two in a line, with bold and with a wikilink inside, inside a heading (its anchor and `heading_key` without the marks), a table cell, a callout title; each "stays text" case above; `a == b and c == d` stays text.
- Tasks: the three markers; nested lists; an ordered list; `[ ]` without a space behind, `[-] `, in a plain paragraph, `[x](https://…)` as a link: all unchanged; a wikilink right after the marker keeps its line number, also on the second line of the item.
- Footnotes: reference and definition, used twice, inline, a definition of two paragraphs with a list, one never referred to, a reference without a definition (stays text), `[^1]` in code; a wikilink in each kind is in `parse_page` with its line and is linked in the HTML, with links before and after it in the right order; a heading in a definition keeps `h-n` in step with `parse_page` and `page_sections`.
- Property over random mixes of all pieces (headings, links, callouts, comments, code, marks, tasks, footnotes): `len(parse_page(t).links)` links are accepted by `render_page`; the numbers of headings agree in all three functions; rendering twice gives the same.
- Allow-list: raw HTML with `<li id="x">`, `<a id="h-1">`, `<li id="h-1">`, `<section onclick>`, `<section class="module">`, `<input type="checkbox">`: only what is listed is left.
- Time: 200 000 characters of `=`, of `==a`, of `[^`, of `^[`, of `- [ ] ` each parse and render in seconds, not minutes (as the tests of comments do). If the footnote plugin is slow on one of them, stop and report the numbers.
- Reader: a page whose bytes did not change gets its new HTML and links at the next scan (`apps/reader/tests/test_scan.py`).

## Checks to run
The three test files, `backend/shared/tests`, `backend/apps/reader/tests`, the assistant's tests of chunks (`-k "chunk or section or index"`), `backend/tests/test_architecture.py`; the canary scan with `-k "reader"`; the light `check.py` steps.

## Done when
A page with a highlight, a task list and a footnote reads in the Reader as in Obsidian. A behaviour the spec leaves open: stop and report.
