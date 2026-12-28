"""Pure text, prompt, export, round-trip and parsing rules for AI summaries
(docs/modules/work-parts.md → Summaries with an AI)."""

from __future__ import annotations

from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from apps.fiction.summaries import STORY_WORDS
from apps.film.summaries import FILM_WORDS
from apps.portability.summaries.diff import (
    RowState,
    StoredArc,
    part_row,
    stage_row,
    work_text_row,
)
from apps.portability.summaries.parse import read_answer
from apps.portability.summaries.text import (
    NO_SECTION_ERROR,
    TOO_MANY_ITEMS_ERROR,
    PartLine,
    StageLine,
    escape_ideas,
    escape_summary,
    export_document,
    format_stage_heading,
    parts_prompt,
    split_stage_heading,
    whole_prompt,
)
from shared.ids import new_id
from shared.text import clean_multiline, normalize_name
from shared.work_place import STORY_RANGE, RangeEnd, WorkRange, show_range

# --- word-for-word prompts ----------------------------------------------------------------


def test_story_parts_prompt_matches_spec_word_for_word() -> None:
    text = parts_prompt(
        words=STORY_WORDS,
        title="Kiếm Mộng Giang Hồ",
        meta_line="Tên khác: 剑梦江湖 · Tác giả: Lâm Vân",
        parts=[
            PartLine("0:chapter:1", "Chương 1"),
            PartLine("0:chapter:2", "Chương 2", title="Hạ sơn"),
        ],
        stage_example=STORY_WORDS.stage_example_range,
    )
    assert text == (
        "Bạn hãy tóm tắt truyện dưới đây bằng tiếng Việt, theo đúng các tiêu đề có sẵn.\n"
        "- Kể cả tình tiết quan trọng và kết truyện. Chỉ viết điều có trong truyện; "
        "không biết thì để trống mục đó.\n"
        "- Mỗi chương khoảng 100 đến 200 từ.\n"
        "- Giai đoạn là một sự kiện hoặc một chặng của truyện. Thay dòng mẫu “Tên giai đoạn” "
        "bằng tên và khoảng chương thật, có bao nhiêu giai đoạn thì ghi bấy nhiêu dòng.\n"
        "- Giữ nguyên các dòng khác bắt đầu bằng #. Trả lời bằng một khối markdown, "
        "không thêm lời ngoài.\n"
        "\n"
        "# Kiếm Mộng Giang Hồ\n"
        "Tên khác: 剑梦江湖 · Tác giả: Lâm Vân\n"
        "\n"
        "## Giai đoạn\n"
        "### Tên giai đoạn (chương 1 - 20)\n"
        "\n"
        "## Từng chương\n"
        "### Chương 1\n"
        "### Chương 2: Hạ sơn"
    )


def test_story_whole_prompt_matches_spec_word_for_word() -> None:
    text = whole_prompt(
        words=STORY_WORDS,
        title="Kiếm Mộng Giang Hồ",
        meta_line="Tên khác: 剑梦江湖 · Tác giả: Lâm Vân",
        part_summaries=[
            PartLine("0:chapter:1", "Chương 1", summary="Lâm Phong lên núi."),
            PartLine("0:chapter:2", "Chương 2", summary="Gặp sư phụ.\n## Bối cảnh mới"),
        ],
        stage_example=STORY_WORDS.stage_example_range,
    )
    assert text == (
        "Bạn hãy tóm tắt truyện dưới đây bằng tiếng Việt, theo đúng các tiêu đề có sẵn.\n"
        "- Kể cả tình tiết quan trọng và kết truyện. Chỉ viết điều có trong truyện; "
        "không biết thì để trống mục đó.\n"
        "- Giai đoạn là một sự kiện hoặc một chặng của truyện. Thay dòng mẫu “Tên giai đoạn” "
        "bằng tên và khoảng chương thật, có bao nhiêu giai đoạn thì ghi bấy nhiêu dòng.\n"
        "- Giữ nguyên các dòng khác bắt đầu bằng #. Trả lời bằng một khối markdown, "
        "không thêm lời ngoài.\n"
        "\n"
        "Chương 1: Lâm Phong lên núi.\n"
        "Chương 2: Gặp sư phụ.\n"
        "\\## Bối cảnh mới\n"
        "\n"
        "# Kiếm Mộng Giang Hồ\n"
        "Tên khác: 剑梦江湖 · Tác giả: Lâm Vân\n"
        "\n"
        "## Tóm tắt toàn bộ\n"
        "\n"
        "## Ý tưởng để học\n"
        "### Thế giới\n"
        "### Nhân vật\n"
        "### Xung đột\n"
        "### Bất ngờ\n"
        "\n"
        "## Giai đoạn\n"
        "### Tên giai đoạn (chương 1 - 20)"
    )


def test_story_in_volumes_parts_prompt_shows_volume_headings() -> None:
    text = parts_prompt(
        words=STORY_WORDS,
        title="Trường Ca",
        meta_line="",
        parts=[
            PartLine("3:chapter:2", "Quyển 3, chương 2", title="Khai chiến"),
            PartLine("3:extra:1", "Quyển 3, ngoại truyện 1"),
        ],
        stage_example="quyển 1, chương 1 - 20",
    )
    assert text == (
        "Bạn hãy tóm tắt truyện dưới đây bằng tiếng Việt, theo đúng các tiêu đề có sẵn.\n"
        "- Kể cả tình tiết quan trọng và kết truyện. Chỉ viết điều có trong truyện; "
        "không biết thì để trống mục đó.\n"
        "- Mỗi chương khoảng 100 đến 200 từ.\n"
        "- Giai đoạn là một sự kiện hoặc một chặng của truyện. Thay dòng mẫu “Tên giai đoạn” "
        "bằng tên và khoảng chương thật, có bao nhiêu giai đoạn thì ghi bấy nhiêu dòng.\n"
        "- Giữ nguyên các dòng khác bắt đầu bằng #. Trả lời bằng một khối markdown, "
        "không thêm lời ngoài.\n"
        "\n"
        "# Trường Ca\n"
        "\n"
        "## Giai đoạn\n"
        "### Tên giai đoạn (quyển 1, chương 1 - 20)\n"
        "\n"
        "## Từng chương\n"
        "### Quyển 3, chương 2: Khai chiến\n"
        "### Quyển 3, ngoại truyện 1"
    )
    assert read_answer(text, STORY_WORDS).errors == ()


def test_film_parts_and_whole_prompts_match_spec_word_for_word() -> None:
    parts_text = parts_prompt(
        words=FILM_WORDS,
        title="Mùa Hè Năm Ấy",
        meta_line="Đạo diễn: Trần Minh",
        parts=[
            PartLine("1:3", "Mùa 1 tập 3", title="Mưa đêm"),
            PartLine("2:1", "Mùa 2 tập 1"),
        ],
        stage_example=FILM_WORDS.stage_example_range,
    )
    assert parts_text == (
        "Bạn hãy tóm tắt phim dưới đây bằng tiếng Việt, theo đúng các tiêu đề có sẵn.\n"
        "- Kể cả tình tiết quan trọng và kết phim. Chỉ viết điều có trong phim; "
        "không biết thì để trống mục đó.\n"
        "- Mỗi tập khoảng 100 đến 200 từ.\n"
        "- Giai đoạn là một sự kiện hoặc một chặng của phim. Thay dòng mẫu “Tên giai đoạn” "
        "bằng tên và khoảng tập thật, có bao nhiêu giai đoạn thì ghi bấy nhiêu dòng.\n"
        "- Giữ nguyên các dòng khác bắt đầu bằng #. Trả lời bằng một khối markdown, "
        "không thêm lời ngoài.\n"
        "\n"
        "# Mùa Hè Năm Ấy\n"
        "Đạo diễn: Trần Minh\n"
        "\n"
        "## Giai đoạn\n"
        "### Tên giai đoạn (mùa 1, tập 4 - 9)\n"
        "\n"
        "## Từng tập\n"
        "### Mùa 1 tập 3: Mưa đêm\n"
        "### Mùa 2 tập 1"
    )

    whole_no_episodes = whole_prompt(
        words=FILM_WORDS,
        title="Phim Lẻ Thử",
        meta_line="",
        part_summaries=[],
        stage_example=FILM_WORDS.stage_example_range,
    )
    assert whole_no_episodes == (
        "Bạn hãy tóm tắt phim dưới đây bằng tiếng Việt, theo đúng các tiêu đề có sẵn.\n"
        "- Kể cả tình tiết quan trọng và kết phim. Chỉ viết điều có trong phim; "
        "không biết thì để trống mục đó.\n"
        "- Giai đoạn là một sự kiện hoặc một chặng của phim. Thay dòng mẫu “Tên giai đoạn” "
        "bằng tên và khoảng tập thật, có bao nhiêu giai đoạn thì ghi bấy nhiêu dòng.\n"
        "- Giữ nguyên các dòng khác bắt đầu bằng #. Trả lời bằng một khối markdown, "
        "không thêm lời ngoài.\n"
        "\n"
        "# Phim Lẻ Thử\n"
        "\n"
        "## Tóm tắt toàn bộ\n"
        "\n"
        "## Ý tưởng để học\n"
        "### Thế giới\n"
        "### Nhân vật\n"
        "### Xung đột\n"
        "### Bất ngờ\n"
        "\n"
        "## Giai đoạn\n"
        "### Tên giai đoạn (mùa 1, tập 4 - 9)"
    )


def test_export_omits_parts_section_for_film_without_episodes() -> None:
    exported = export_document(
        words=FILM_WORDS,
        title="Phim Lẻ",
        meta_line="",
        summary="Tóm tắt phim.",
        ideas="",
        stages=[],
        parts=[],
        include_parts_section=False,
    )
    assert "## Từng tập" not in exported
    assert "Bạn hãy tóm tắt" not in exported
    parsed = read_answer(exported, FILM_WORDS)
    assert parsed.errors == ()
    assert parsed.summary == "Tóm tắt phim."


def test_names_with_hash_linebreak_or_star_cannot_make_a_heading() -> None:
    text = parts_prompt(
        words=STORY_WORDS,
        title="#1 Truyện\n## Giai đoạn giả\n*Đặc biệt*",
        meta_line="Tên khác: Tên\n### Chương 99 · Tác giả: # Tác giả\n*Sao*",
        parts=[PartLine("0:chapter:1", "Chương 1", title="Tiêu đề\n## Không phải mục *hay*")],
        stage_example=STORY_WORDS.stage_example_range,
    )
    # Only the intended `# `, `## Giai đoạn`, `## Từng chương`, and two `### ` headings exist.
    lines = text.splitlines()
    assert [line for line in lines if line.startswith("# ")] == [
        "# #1 Truyện ## Giai đoạn giả *Đặc biệt*"
    ]
    assert [line for line in lines if line.startswith("## ")] == ["## Giai đoạn", "## Từng chương"]
    assert [line for line in lines if line.startswith("### ")] == [
        "### Tên giai đoạn (chương 1 - 20)",
        "### Chương 1: Tiêu đề ## Không phải mục *hay*",
    ]
    # Reading the generated template back sees zero errors!
    parsed = read_answer(text, STORY_WORDS)
    assert parsed.errors == ()
    assert parsed.title == "#1 Truyện ## Giai đoạn giả *Đặc biệt*"


# --- reading rules ------------------------------------------------------------------------


def test_reading_skips_preamble_meta_and_outer_code_fence() -> None:
    raw = (
        "\ufeffĐây là câu trả lời:\r\n"
        "Chương 1: Tóm tắt cũ\r\n"
        "\\## Không phải mục\r\n"
        "```markdown\r\n"
        "# Kiếm Mộng Giang Hồ\r\n"
        "Tên khác: 剑梦江湖 · Tác giả: Lâm Vân\r\n"
        "\r\n"
        "## TỪNG CHƯƠNG\r\n"
        "### Chương 1: Khởi đầu\r\n"
        "Mở đầu câu chuyện.\r\n"
        "#### Ghi chú nhỏ\r\n"
        "Vẫn là chữ.\r\n"
        "### Chương 2\r\n"
        "\r\n"
        "## giai đoạn\r\n"
        "### Tên giai đoạn (chương 1 - 20)\r\n"
        "### Đại hội tông môn (chương 1 - 10)\r\n"
        "Thi đấu.\r\n"
        "### Kết cục\r\n"
        "Đoàn viên.\r\n"
        "\r\n"
        "## ý tưởng để học\r\n"
        "### Thế giới\r\n"
        "Linh khí.\r\n"
        "### Nhân vật\r\n"
        "### Xung đột\r\n"
        "Chính tà.\r\n"
        "### Bất ngờ\r\n"
        "\r\n"
        "## tóm tắt toàn bộ\r\n"
        "Cả câu chuyện.\r\n"
        "```\r\n"
    )
    parsed = read_answer(raw, STORY_WORDS)
    assert parsed.errors == ()
    assert parsed.title == "Kiếm Mộng Giang Hồ"
    assert parsed.summary == "Cả câu chuyện."
    assert parsed.ideas == "### Thế giới\nLinh khí.\n### Xung đột\nChính tà."
    assert [(s.name, s.work_range, s.summary) for s in parsed.stages] == [
        (
            "Đại hội tông môn",
            WorkRange(RangeEnd(None, Decimal("1")), RangeEnd(None, Decimal("10"))),
            "Thi đấu.",
        ),
        ("Kết cục", None, "Đoàn viên."),
    ]
    assert [(p.key, p.label, p.title, p.summary) for p in parsed.parts] == [
        ("0:chapter:1", "Chương 1", "Khởi đầu", "Mở đầu câu chuyện.\n#### Ghi chú nhỏ\nVẫn là chữ.")
    ]


def test_reading_accepts_nfd_vietnamese_and_answer_without_h1_title() -> None:
    import unicodedata

    nfd = unicodedata.normalize(
        "NFD",
        "## Tóm tắt toàn bộ\nCâu chuyện đầy đủ.\n\n## Từng chương\n### Ngoại truyện 1\nVui.",
    )
    parsed = read_answer(nfd, STORY_WORDS)
    assert parsed.errors == ()
    assert parsed.title is None
    assert parsed.summary == unicodedata.normalize("NFC", "Câu chuyện đầy đủ.")
    assert len(parsed.parts) == 1
    assert parsed.parts[0].key == "0:extra:1"
    assert parsed.parts[0].label == "Ngoại truyện 1"


def test_reading_keeps_code_fence_in_body_when_no_opening_fence_above() -> None:
    raw = "# Truyện\n\n## Tóm tắt toàn bộ\nMở đầu:\n```\nđoạn mã\n```"
    parsed = read_answer(raw, STORY_WORDS)
    assert parsed.errors == ()
    assert parsed.summary == "Mở đầu:\n```\nđoạn mã\n```"


def test_reading_preserves_owner_ideas_ending_with_empty_h3_on_round_trip() -> None:
    owner_ideas = "### Thế giới\nRộng lớn.\n### Bất ngờ"
    exported = export_document(
        words=STORY_WORDS,
        title="Truyện",
        meta_line="",
        summary="",
        ideas=owner_ideas,
        stages=[],
        parts=[],
        include_parts_section=True,
    )
    assert "\\### Bất ngờ" in exported
    parsed = read_answer(exported, STORY_WORDS)
    assert parsed.errors == ()
    assert parsed.ideas == owner_ideas


def test_reading_film_episodes_and_stages_with_and_without_title_or_range() -> None:
    raw = (
        "# Phim Thử\n"
        "Đạo diễn: Trần Minh\n"
        "\n"
        "## Giai đoạn\n"
        "### Tên giai đoạn (mùa 1, tập 4 - 9)\n"
        "### Phần mở (mùa 1, tập 1 - 3)\n"
        "Giới thiệu.\n"
        "### Cao trào ()\n"
        "Căng thẳng.\n"
        "\n"
        "## Từng tập\n"
        "### Mùa 1 tập 3: Mưa đêm\n"
        "Tóm tắt tập 3.\n"
        "### Mùa 2 tập 1\n"
        "Tóm tắt mùa 2 tập 1.\n"
    )
    parsed = read_answer(raw, FILM_WORDS)
    assert parsed.errors == ()
    assert [(s.name, s.work_range, s.summary) for s in parsed.stages] == [
        (
            "Phần mở",
            WorkRange(RangeEnd(1, Decimal("1")), RangeEnd(1, Decimal("3"))),
            "Giới thiệu.",
        ),
        ("Cao trào", None, "Căng thẳng."),
    ]
    assert [(p.key, p.label, p.title, p.summary) for p in parsed.parts] == [
        ("1:3", "Mùa 1 tập 3", "Mưa đêm", "Tóm tắt tập 3."),
        ("2:1", "Mùa 2 tập 1", None, "Tóm tắt mùa 2 tập 1."),
    ]


# --- reading errors with exact line numbers and messages ----------------------------------


def test_reading_reports_no_section_found() -> None:
    for raw in ("Chỉ có đoạn văn thường.", "# Tên truyện\n", ""):
        parsed = read_answer(raw, STORY_WORDS)
        assert [e.message for e in parsed.errors] == [NO_SECTION_ERROR]


def test_reading_reports_unknown_section_for_story_and_film() -> None:
    story = read_answer("# A\n\n## Từng tập\n### Mùa 1 tập 1\nX", STORY_WORDS)
    assert [(e.line, e.message) for e in story.errors] == [
        (
            3,
            "Dòng 3: không có mục “Từng tập”. Các mục: Tóm tắt toàn bộ, Ý tưởng để học, "
            "Giai đoạn, Từng chương.",
        )
    ]
    film = read_answer("# A\n\n## Khác\nX", FILM_WORDS)
    assert [(e.line, e.message) for e in film.errors] == [
        (
            3,
            "Dòng 3: không có mục “Khác”. Các mục: Tóm tắt toàn bộ, Ý tưởng để học, "
            "Giai đoạn, Từng tập.",
        )
    ]


def test_reading_reports_text_outside_an_item_with_line_number() -> None:
    raw = (
        "# Truyện\n"
        "Tên khác: A\n"
        "Chữ lạc chỗ trên cùng.\n"
        "## Giai đoạn\n"
        "Chữ lạc dưới giai đoạn.\n"
        "### Mở đầu\n"
        "Ổn.\n"
        "## Từng chương\n"
        "Chữ lạc dưới từng chương.\n"
        "### Chương 1\n"
        "Ổn.\n"
    )
    parsed = read_answer(raw, STORY_WORDS)
    assert [(e.line, e.message) for e in parsed.errors] == [
        (3, "Dòng 3: đoạn này chưa thuộc mục nào. Đặt nó dưới một dòng “## …” hoặc “### …”."),
        (5, "Dòng 5: đoạn này chưa thuộc mục nào. Đặt nó dưới một dòng “## …” hoặc “### …”."),
        (9, "Dòng 9: đoạn này chưa thuộc mục nào. Đặt nó dưới một dòng “## …” hoặc “### …”."),
    ]


def test_reading_reports_second_title_and_title_after_section() -> None:
    second = read_answer("# Truyện 1\n# Truyện 2\n## Tóm tắt toàn bộ\nA", STORY_WORDS)
    assert [(e.line, e.message) for e in second.errors] == [
        (2, "Dòng 2: dòng tên “# …” chỉ ở đầu bài. Mỗi lần nhập một truyện.")
    ]
    after = read_answer("## Tóm tắt toàn bộ\nA\n# Phim 2\n## Giai đoạn\n", FILM_WORDS)
    assert [(e.line, e.message) for e in after.errors] == [
        (3, "Dòng 3: dòng tên “# …” chỉ ở đầu bài. Mỗi lần nhập một phim.")
    ]


def test_reading_reports_bad_chapter_episode_and_stage_lines() -> None:
    story = read_answer(
        "# A\n## Giai đoạn\n### Đại hội (không đọc được)\nX\n## Từng chương\n### Tập 1\nY",
        STORY_WORDS,
    )
    assert [(e.line, e.message) for e in story.errors] == [
        (3, "Dòng 3: ghi như “### Đại hội tông môn (chương 40 - 62)”."),
        (6, "Dòng 6: ghi như “### Chương 12: Tên” hoặc “### Ngoại truyện 1”."),
    ]
    film = read_answer(
        "# A\n## Giai đoạn\n### Đại hội (chương 1 - 2)\nX\n## Từng tập\n"
        "### Mùa 1\nY\n### Tập 3\nZ\n### 3\nW",
        FILM_WORDS,
    )
    assert [(e.line, e.message) for e in film.errors] == [
        (3, "Dòng 3: ghi như “### Đại hội tông môn (mùa 1, tập 4 - 9)”."),
        (6, "Dòng 6: ghi như “### Mùa 1 tập 3: Tên”."),
        (8, "Dòng 8: ghi như “### Mùa 1 tập 3: Tên”."),
        (10, "Dòng 10: ghi như “### Mùa 1 tập 3: Tên”."),
    ]


def test_reading_refuses_chapter_or_episode_heading_inside_whole_summary_and_stages() -> None:
    story_whole = read_answer(
        "# Truyện\n"
        "## Tóm tắt toàn bộ\n"
        "Mở đầu.\n"
        "### Bối cảnh\n"
        "Thế giới cổ đại.\n"
        "### 2012\n"
        "Năm đó.\n"
        "### Quyển 1\n"
        "Phần đầu.\n"
        "### Chương 1: Khởi đầu\n"
        "Lạc chỗ.\n"
        "### Ngoại truyện 1\n"
        "Cũng lạc chỗ.\n",
        STORY_WORDS,
    )
    assert [(e.line, e.message) for e in story_whole.errors] == [
        (10, "Dòng 10: “### Chương 1: Khởi đầu” phải nằm dưới dòng “## Từng chương”."),
        (12, "Dòng 12: “### Ngoại truyện 1” phải nằm dưới dòng “## Từng chương”."),
    ]

    story_stages = read_answer(
        "# Truyện\n"
        "## Giai đoạn\n"
        "### 2012\n"
        "Một chặng tên số.\n"
        "### Quyển 1\n"
        "Một chặng tên quyển.\n"
        "### Chương 1: Khởi đầu\n"
        "Lạc chỗ.\n"
        "### Ngoại truyện 1\n",
        STORY_WORDS,
    )
    assert [(e.line, e.message) for e in story_stages.errors] == [
        (7, "Dòng 7: “### Chương 1: Khởi đầu” phải nằm dưới dòng “## Từng chương”."),
        (9, "Dòng 9: “### Ngoại truyện 1” phải nằm dưới dòng “## Từng chương”."),
    ]
    assert [(s.name, s.summary) for s in story_stages.stages] == [
        ("2012", "Một chặng tên số."),
        ("Quyển 1", "Một chặng tên quyển."),
    ]

    film_whole = read_answer(
        "# Phim\n"
        "## Tóm tắt toàn bộ\n"
        "Mở đầu.\n"
        "### 3\n"
        "Ba năm.\n"
        "### Mùa 1\n"
        "Mùa đầu.\n"
        "### Tập 3\n"
        "Lạc chỗ.\n"
        "### Mùa 1 tập 3\n"
        "Cũng lạc chỗ.\n",
        FILM_WORDS,
    )
    assert [(e.line, e.message) for e in film_whole.errors] == [
        (8, "Dòng 8: “### Tập 3” phải nằm dưới dòng “## Từng tập”."),
        (10, "Dòng 10: “### Mùa 1 tập 3” phải nằm dưới dòng “## Từng tập”."),
    ]

    film_stages = read_answer(
        "# Phim\n"
        "## Giai đoạn\n"
        "### 2012\n"
        "Năm 2012.\n"
        "### 3\n"
        "Số 3.\n"
        "### Mùa 1\n"
        "Cả mùa đầu.\n"
        "### Tập 3\n"
        "Lạc chỗ.\n"
        "### Mùa 1 tập 3\n",
        FILM_WORDS,
    )
    assert [(e.line, e.message) for e in film_stages.errors] == [
        (9, "Dòng 9: “### Tập 3” phải nằm dưới dòng “## Từng tập”."),
        (11, "Dòng 11: “### Mùa 1 tập 3” phải nằm dưới dòng “## Từng tập”."),
    ]
    assert [(s.name, s.summary) for s in film_stages.stages] == [
        ("2012", "Năm 2012."),
        ("3", "Số 3."),
        ("Mùa 1", "Cả mùa đầu."),
    ]

    # Non-chapter ### stays text, and an escaped chapter-like ### reads back as text.
    ok = read_answer(
        "# Truyện\n"
        "## Tóm tắt toàn bộ\n"
        "### Bối cảnh\n"
        "Hay.\n"
        "### 2012\n"
        "Năm đó.\n"
        "### Quyển 1\n"
        "Phần một.\n"
        "\\### Chương 1: Khởi đầu\n"
        "Tiếp.",
        STORY_WORDS,
    )
    assert ok.errors == ()
    assert ok.summary == (
        "### Bối cảnh\nHay.\n### 2012\nNăm đó.\n### Quyển 1\nPhần một.\n"
        "### Chương 1: Khởi đầu\nTiếp."
    )


def test_stages_named_like_chapters_or_episodes_export_and_read_back_as_same() -> None:
    rev = new_id()
    for words, names in (
        (STORY_WORDS, ("Chương 1", "Ngoại truyện 1: Kết")),
        (FILM_WORDS, ("Tập 3",)),
    ):
        stages = [StageLine(name, None, f"Tóm tắt {name}.") for name in names]
        exported = export_document(
            words=words,
            title="Tác phẩm",
            meta_line="",
            summary="",
            ideas="",
            stages=stages,
            parts=[],
            include_parts_section=True,
        )
        for name in names:
            assert f"### {name} ()" in exported
        parsed = read_answer(exported, words)
        assert parsed.errors == ()
        assert [(s.name, s.work_range, s.summary) for s in parsed.stages] == [
            (name, None, f"Tóm tắt {name}.") for name in names
        ]
        for parsed_stage in parsed.stages:
            existing = StoredArc(
                pk=new_id(),
                rev=rev,
                name=parsed_stage.name,
                normalized=normalize_name(parsed_stage.name),
                work_range=None,
                summary=parsed_stage.summary,
            )
            row, _ = stage_row(parsed_stage, existing, style=words.range_style)
            assert row.state is RowState.SAME


def test_reading_skips_blank_lines_between_title_and_metadata_line() -> None:
    raw = (
        "# Kiếm Mộng Giang Hồ\n"
        "\n"
        "Tên khác: 剑梦江湖 · Tác giả: Lâm Vân\n"
        "\n"
        "## Tóm tắt toàn bộ\n"
        "Cả câu chuyện.\n"
    )
    parsed = read_answer(raw, STORY_WORDS)
    assert parsed.errors == ()
    assert parsed.title == "Kiếm Mộng Giang Hồ"
    assert parsed.summary == "Cả câu chuyện."


def test_diff_state_uses_only_the_fields_that_change() -> None:
    from apps.portability.summaries.text import ParsedPart, ParsedStage
    from apps.portability.summaries.works import StoredPart

    rev = new_id()
    r1 = WorkRange(RangeEnd(None, Decimal("1")), RangeEnd(None, Decimal("5")))
    r2 = WorkRange(RangeEnd(None, Decimal("1")), RangeEnd(None, Decimal("10")))

    # Parts: 1) nothing changes -> Giống; 2) existing name + first summary -> Mới;
    # 3) existing summary + first name -> Mới; 4) replacing non-empty name or summary -> Thay.
    part_base = StoredPart(new_id(), rev, "0:chapter:1", "Chương 1", "Tên 1", "Tóm tắt 1.")
    assert (
        part_row(ParsedPart(1, "0:chapter:1", "Chương 1", "Tên 1", "Tóm tắt 1."), part_base)[
            0
        ].state
        is RowState.SAME
    )

    part_titled = StoredPart(new_id(), rev, "0:chapter:1", "Chương 1", "Tên 1", "")
    assert (
        part_row(ParsedPart(1, "0:chapter:1", "Chương 1", "Tên 1", "Tóm tắt mới."), part_titled)[
            0
        ].state
        is RowState.NEW
    )

    part_untitled = StoredPart(new_id(), rev, "0:chapter:1", "Chương 1", "", "Tóm tắt 1.")
    assert (
        part_row(ParsedPart(1, "0:chapter:1", "Chương 1", "Tên mới", "Tóm tắt 1."), part_untitled)[
            0
        ].state
        is RowState.NEW
    )

    assert (
        part_row(ParsedPart(1, "0:chapter:1", "Chương 1", "Tên mới", "Tóm tắt 1."), part_base)[
            0
        ].state
        is RowState.CHANGE
    )
    assert (
        part_row(ParsedPart(1, "0:chapter:1", "Chương 1", None, "Tóm tắt khác."), part_base)[
            0
        ].state
        is RowState.CHANGE
    )

    # Stages: the same four cases.
    arc_base = StoredArc(new_id(), rev, "Đại hội", "đại hội", r1, "Tóm tắt cũ.")
    assert (
        stage_row(
            ParsedStage(1, "Đại hội", "đại hội", r1, "Tóm tắt cũ."), arc_base, style=STORY_RANGE
        )[0].state
        is RowState.SAME
    )

    arc_ranged = StoredArc(new_id(), rev, "Đại hội", "đại hội", r1, "")
    assert (
        stage_row(
            ParsedStage(1, "Đại hội", "đại hội", r1, "Tóm tắt mới."), arc_ranged, style=STORY_RANGE
        )[0].state
        is RowState.NEW
    )

    arc_unranged = StoredArc(new_id(), rev, "Đại hội", "đại hội", None, "Tóm tắt cũ.")
    assert (
        stage_row(
            ParsedStage(1, "Đại hội", "đại hội", r1, "Tóm tắt cũ."), arc_unranged, style=STORY_RANGE
        )[0].state
        is RowState.NEW
    )

    assert (
        stage_row(
            ParsedStage(1, "Đại hội", "đại hội", r2, "Tóm tắt cũ."), arc_base, style=STORY_RANGE
        )[0].state
        is RowState.CHANGE
    )
    assert (
        stage_row(
            ParsedStage(1, "Đại hội", "đại hội", None, "Tóm tắt mới."), arc_base, style=STORY_RANGE
        )[0].state
        is RowState.CHANGE
    )


def test_reading_reports_duplicate_items_by_meaning() -> None:
    raw = (
        "# A\n"
        "## Tóm tắt toàn bộ\n"
        "Một.\n"
        "## tóm tắt toàn bộ\n"
        "Hai.\n"
        "## Giai đoạn\n"
        "### Đại hội tông môn\n"
        "A\n"
        "### ĐẠI HỘI TÔNG MÔN (chương 1 - 2)\n"
        "B\n"
        "## Từng chương\n"
        "### Chương 1\n"
        "C\n"
        "### chương 01: Tên khác\n"
        "D\n"
    )
    parsed = read_answer(raw, STORY_WORDS)
    assert [(e.line, e.message) for e in parsed.errors] == [
        (4, "Dòng 4: “Tóm tắt toàn bộ” có hai lần."),
        (9, "Dòng 9: “ĐẠI HỘI TÔNG MÔN” có hai lần."),
        (14, "Dòng 14: “Chương 1” có hai lần."),
    ]


def test_reading_accepts_1000_items_and_refuses_1001() -> None:
    ok_lines = ["# Truyện", "## Từng chương"] + [
        f"### Chương {i}\nTóm tắt {i}." for i in range(1, 1001)
    ]
    ok = read_answer("\n".join(ok_lines), STORY_WORDS)
    assert ok.errors == ()
    assert len(ok.parts) == 1000

    too_many = read_answer("\n".join([*ok_lines, "### Chương 1001\nTóm tắt 1001."]), STORY_WORDS)
    assert [e.message for e in too_many.errors] == [TOO_MANY_ITEMS_ERROR]


# --- hypothesis round-trip ----------------------------------------------------------------

_TRICKY_LINE = st.one_of(
    st.text(
        alphabet=st.characters(exclude_categories=["Cs"], exclude_characters="\r\n"),
        max_size=25,
    ),
    st.sampled_from(
        [
            "# đầu dòng",
            "## mục giả",
            "### tiêu đề phụ",
            "\\### đã thoát",
            "\\\\## hai gạch",
            "#### bốn dấu",
            "```",
            "```markdown",
            "### Bất ngờ",
            "",
            "   ",
        ]
    ),
)
_MULTILINE = st.lists(_TRICKY_LINE, min_size=1, max_size=8).map(
    lambda lines: clean_multiline("\n".join(lines))
)
_STAGE_NAME = st.one_of(
    st.sampled_from(
        [
            "Finale (chương 1 - 2)",
            "Kết ()",
            "Arc (a (b))",
            "Phần (1)",
            "Đại hội tông môn",
            "Mở đầu (abc",
            "Chương 1",
            "Ngoại truyện 1: Kết",
            "Tập 3",
            "2012",
            "Quyển 1",
            "Mùa 1",
        ]
    ),
    st.text(
        alphabet=st.sampled_from("abcdeABCDE0123 ()-[]#*_àáảãạđ"),
        min_size=1,
        max_size=30,
    )
    .map(lambda s: " ".join(s.split()))
    .filter(lambda s: bool(normalize_name(s)) and len(s) <= 200),
)


@given(
    is_film=st.booleans(),
    summary=_MULTILINE,
    ideas=_MULTILINE,
    stage_name=_STAGE_NAME,
    has_range=st.booleans(),
    stage_summary=_MULTILINE.filter(bool),
    part_summary=_MULTILINE.filter(bool),
)
@settings(max_examples=100, deadline=None)
def test_export_and_read_round_trips_arbitrary_texts_and_stage_names(
    is_film: bool,
    summary: str,
    ideas: str,
    stage_name: str,
    has_range: bool,
    stage_summary: str,
    part_summary: str,
) -> None:
    words = FILM_WORDS if is_film else STORY_WORDS
    work_range = (
        WorkRange(
            RangeEnd(1 if is_film else None, Decimal("1")),
            RangeEnd(1 if is_film else None, Decimal("2")),
        )
        if has_range
        else None
    )
    part_key, part_label = ("1:1", "Mùa 1 tập 1") if is_film else ("0:chapter:1", "Chương 1")
    exported = export_document(
        words=words,
        title="Truyện Kiểm Thử",
        meta_line="Tên khác: Alias · Đạo diễn: Người"
        if is_film
        else "Tên khác: Alias · Tác giả: Tác giả",
        summary=summary,
        ideas=ideas,
        stages=[StageLine(stage_name, work_range, stage_summary)],
        parts=[PartLine(part_key, part_label, title="Tên 1", summary=part_summary)],
        include_parts_section=True,
    )
    parsed = read_answer(exported, words)
    assert parsed.errors == ()
    assert parsed.summary == (summary or None)
    assert parsed.ideas == (ideas or None)
    assert len(parsed.stages) == 1
    assert parsed.stages[0].name == stage_name
    assert parsed.stages[0].work_range == work_range
    assert parsed.stages[0].summary == stage_summary
    assert len(parsed.parts) == 1
    assert parsed.parts[0].title == "Tên 1"
    assert parsed.parts[0].summary == part_summary

    rev = new_id()
    if parsed.summary is not None:
        row, _ = work_text_row(
            key="summary",
            label="Tóm tắt toàn bộ",
            existing=summary,
            incoming=parsed.summary,
            rev=rev,
        )
        assert row.state is RowState.SAME
    if parsed.ideas is not None:
        row, _ = work_text_row(
            key="ideas", label="Ý tưởng để học", existing=ideas, incoming=parsed.ideas, rev=rev
        )
        assert row.state is RowState.SAME
    existing_arc = StoredArc(
        pk=new_id(),
        rev=rev,
        name=stage_name,
        normalized=normalize_name(stage_name),
        work_range=work_range,
        summary=stage_summary,
    )
    s_row, _ = stage_row(parsed.stages[0], existing_arc, style=words.range_style)
    assert s_row.state is RowState.SAME
    from apps.portability.summaries.works import StoredPart

    existing_part = StoredPart(
        pk=new_id(),
        rev=rev,
        key=part_key,
        label=part_label,
        title="Tên 1",
        summary=part_summary,
    )
    p_row, _ = part_row(parsed.parts[0], existing_part)
    assert p_row.state is RowState.SAME


def test_stage_heading_helpers_round_trip_tricky_names() -> None:
    for words, work_range, names in (
        (
            STORY_WORDS,
            WorkRange(RangeEnd(None, Decimal("1")), RangeEnd(None, Decimal("2"))),
            (
                "Finale (chương 1 - 2)",
                "Kết ()",
                "Arc (a (b))",
                "Mở đầu",
                "Chương 1",
                "Ngoại truyện 1: Kết",
            ),
        ),
        (
            FILM_WORDS,
            WorkRange(RangeEnd(1, Decimal("4")), RangeEnd(1, Decimal("9"))),
            ("Finale (mùa 1, tập 1 - 2)", "Kết ()", "Mở đầu", "Tập 3"),
        ),
    ):
        for name in names:
            headed = format_stage_heading(name, None, words=words)
            parsed_name, parsed_range, _ = split_stage_heading(headed)
            assert (parsed_name, parsed_range) == (name, None)

            headed_r = format_stage_heading(name, work_range, words=words)
            parsed_name_r, parsed_range_r, has_parens = split_stage_heading(headed_r)
            assert (parsed_name_r, has_parens) == (name, True)
            assert parsed_range_r == show_range(
                work_range, style=words.range_style, separator=" - "
            )


def test_escape_helpers_handle_leading_backslashes() -> None:
    assert escape_summary("# a\n## b\n### c\n\\### d\n#### e") == (
        "\\# a\n\\## b\n\\### c\n\\\\### d\n#### e"
    )
    assert escape_ideas("### A\ntext\n### Empty\n### B\n# h1\n\\### C\n### Tail") == (
        "### A\ntext\n\\### Empty\n### B\n\\# h1\n\\\\### C\n\\### Tail"
    )
