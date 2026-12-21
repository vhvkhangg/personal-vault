import re
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.assistant.prompts import Canon
from apps.assistant.retrieval import Source
from shared.ids import new_id


@pytest.mark.parametrize(
    ("key", "folder", "expected"),
    [
        ("ideaverse", "CORE/x", "canon"),
        ("ideaverse", "ideas", "not_canon"),
        ("ideaverse", "SANDBOX/a", "not_canon"),
        ("ideaverse", "cOrE/Cốt Truyện", "canon"),
        ("ideaverse", "REFERENCE", None),
        ("ideaverse", "DOCS/CORE", None),
        ("ideaverse", "TEMPLATES", None),
        ("ideaverse", "", None),
        ("other", "REFERENCE", "canon"),
    ],
)
def test_canon_uses_the_first_folder_only(key: str, folder: str, expected: str | None) -> None:
    from apps.assistant.prompts import canon_of

    assert canon_of(key, folder) == expected


@pytest.mark.parametrize(
    ("text", "parts", "cited"),
    [
        ("One [1].", ("One ", 1, "."), {1}),
        ("[1, 2][1,2]", (1, 2, 1, 2), {1, 2}),
        ("A[0, 2, 99]B[99]C", ("A", 2, "BC"), {2}),
        ("<think>hidden [1]</think>A<think>more</think>B<think>partial", ("AB",), set()),
        ("reasoning…</think>Đáp án [1]", ("Đáp án ", 1), {1}),
        ("<think>a</think>b</think>Đáp án", ("Đáp án",), set()),
        ("a</think>b</THINK>Đáp án", ("Đáp án",), set()),
        ("Đáp án", ("Đáp án",), set()),
        ("<think>only", (), set()),
        (
            "**bold** <b>[2]</b>\n[link](https://invalid.test)",
            ("**bold** <b>", 2, "</b>\n[link](https://invalid.test)"),
            {2},
        ),
    ],
)
def test_parse_answer_keeps_only_valid_citations_as_integers(
    text: str, parts: tuple[str | int, ...], cited: set[int]
) -> None:
    from apps.assistant.prompts import parse_answer

    parsed = parse_answer(text, 2)
    assert parsed.parts == parts
    assert parsed.cited == cited


@pytest.mark.parametrize("facts", [(), ("Có trong một chương.", "Có liên quan.")])
def test_messages_match_the_spec(facts: tuple[str, ...]) -> None:
    from apps.assistant.adapters import ChatMessage
    from apps.assistant.prompts import Canon, build_messages
    from apps.assistant.retrieval import Source

    root = Path(__file__).resolve().parents[4]
    spec = (root / "docs/modules/assistant.md").read_text(encoding="utf-8")
    prompt = re.search(r'^\| System prompt \| "(.*)" \|$', spec, re.MULTILINE)
    assert prompt is not None
    sources = (
        Source(1, "page", new_id(), "Mây", "Ideaverse / CORE", 2, "Vùng núi", "A", Canon.CANON),
        Source(2, "page", new_id(), "Núi", "Ideaverse / IDEAS", None, "", "B", Canon.NOT_CANON),
    )
    user = (
        "Nguồn:\n\n[1] Mây \u203a Vùng núi — Ideaverse / CORE\nA\n\n"
        "[2] Núi — Ideaverse / IDEAS, chưa canon\nB"
    )
    if facts:
        user += "\n\nDữ kiện tra cứu:\n- Có trong một chương.\n- Có liên quan."
    assert build_messages("Mây?", sources, facts) == [
        ChatMessage("system", prompt[1]),
        ChatMessage("user", user + "\n\nCâu hỏi: Mây?"),
    ]


def test_page_title_comes_immediately_before_the_question() -> None:
    from apps.assistant.prompts import build_messages

    _, user = build_messages("Ai vậy?", (), ("Có trong một chương.",), page_title="Trang A")

    assert user.content.endswith("\n\nTrang đang hỏi: Trang A\n\nCâu hỏi: Ai vậy?")


def test_override_replaces_only_the_system_message() -> None:
    from apps.assistant.adapters import ChatMessage
    from apps.assistant.prompts import build_messages

    default = build_messages("Mây?", (), ("Có trong một chương.",))

    assert build_messages("Mây?", (), ("Có trong một chương.",), system="Fixture") == [
        ChatMessage("system", "Fixture"),
        default[1],
    ]


def _source(
    number: int,
    body: str,
    *,
    title: str = "Mây",
    path: str = "",
    location: str = "Ideaverse / CORE",
    canon: Canon = Canon.CANON,
) -> Source:
    return Source(number, "page", new_id(), title, location, None, path, body, canon)


def test_prompt_weight_counts_cjk_as_three_and_vietnamese_nfc_as_one() -> None:
    from apps.assistant.prompts import prompt_weight

    vietnamese = "Tiếng Việt: Đắc Nhân Tâm — ệưắỗ"
    assert prompt_weight(vietnamese) == len(vietnamese)
    assert prompt_weight("ệ") == 1
    assert prompt_weight("\u2e7f") == 1
    assert prompt_weight("\u2e80") == 3
    assert prompt_weight("中あア한") == 12
    assert prompt_weight("Mây 中 ệ") == 9


def test_fit_prompt_under_limit_keeps_all_sources_and_facts() -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, build_messages, fit_prompt, prompt_weight

    sources = (_source(1, "Nội dung một."), _source(2, "Nội dung hai."), _source(3, "Nội dung ba."))
    facts = ("Có trong 1 chương: Chương 1.", "Trang liên quan một bước: Núi.")

    kept_sources, kept_facts = fit_prompt("Mây ở đâu?", sources, facts, page_title="Mây")

    assert kept_sources == sources
    assert kept_facts == facts
    assert (
        prompt_weight(
            build_messages("Mây ở đâu?", kept_sources, kept_facts, page_title="Mây")[1].content
        )
        < MAX_PROMPT_WEIGHT
    )


def test_fit_prompt_at_exact_limit_keeps_all_and_one_over_drops_last_source() -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, build_messages, fit_prompt, prompt_weight

    first = _source(1, "Nội dung đầu.")
    empty_second = _source(2, "")
    facts = ("Có trong 1 chương: Chương 1.",)
    base = prompt_weight(build_messages("Mây?", (first, empty_second), facts)[1].content)
    remaining = MAX_PROMPT_WEIGHT - base
    assert remaining > 1

    at_limit = _source(2, "a" * remaining)
    assert (
        prompt_weight(build_messages("Mây?", (first, at_limit), facts)[1].content)
        == MAX_PROMPT_WEIGHT
    )
    assert fit_prompt("Mây?", (first, at_limit), facts) == ((first, at_limit), facts)

    one_over = _source(2, "a" * (remaining + 1))
    assert (
        prompt_weight(build_messages("Mây?", (first, one_over), facts)[1].content)
        == MAX_PROMPT_WEIGHT + 1
    )
    assert fit_prompt("Mây?", (first, one_over), facts) == ((first,), facts)

    cjk_over = _source(2, "a" * (remaining - 1) + "中")
    assert fit_prompt("Mây?", (first, cjk_over), facts) == ((first,), facts)


def test_fit_prompt_drops_long_last_source_with_unbroken_numbers() -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, fit_prompt

    sources = (
        _source(1, "Ngắn một."),
        _source(2, "Ngắn hai."),
        _source(3, "Ngắn ba."),
        _source(4, "a" * MAX_PROMPT_WEIGHT),
    )
    facts = ("Dữ kiện một.",)

    kept_sources, kept_facts = fit_prompt("Mây?", sources, facts)

    assert kept_sources == sources[:3]
    assert [source.number for source in kept_sources] == [1, 2, 3]
    assert kept_facts == facts


def test_fit_prompt_drops_several_sources_until_within_limit() -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, build_messages, fit_prompt, prompt_weight

    sources = tuple(_source(number, "a" * 3000) for number in range(1, 7))

    kept_sources, kept_facts = fit_prompt("Mây?", sources, ())

    assert len(kept_sources) == 4
    assert [source.number for source in kept_sources] == [1, 2, 3, 4]
    assert kept_facts == ()
    assert (
        prompt_weight(build_messages("Mây?", kept_sources, kept_facts)[1].content)
        <= MAX_PROMPT_WEIGHT
    )


def test_fit_prompt_keeps_first_source_even_when_too_heavy_alone() -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, build_messages, fit_prompt, prompt_weight

    first = _source(1, "中" * 5000)
    second = _source(2, "Ngắn.")
    facts = ("Dữ kiện một.", "Dữ kiện hai.")

    kept_sources, kept_facts = fit_prompt("Mây?", (first, second), facts)

    assert kept_sources == (first,)
    assert kept_facts == ()
    assert (
        prompt_weight(build_messages("Mây?", kept_sources, kept_facts)[1].content)
        > MAX_PROMPT_WEIGHT
    )


def test_fit_prompt_cuts_facts_from_last_line_only_after_reducing_to_one_source() -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, build_messages, fit_prompt, prompt_weight

    first = _source(1, "a" * 11_000)
    second = _source(2, "a" * 1000)
    facts = ("b" * 400, "c" * 400)
    assert (
        prompt_weight(build_messages("Mây?", (first, second), facts)[1].content) > MAX_PROMPT_WEIGHT
    )
    assert (
        prompt_weight(build_messages("Mây?", (first, second), facts[:1])[1].content)
        <= MAX_PROMPT_WEIGHT
    )
    assert fit_prompt("Mây?", (first, second), facts) == ((first,), facts)

    heavy_first = _source(1, "a" * 12_100)
    short_second = _source(2, "a" * 200)
    three_facts = ("x" * 250, "y" * 250, "z" * 250)
    kept_sources, kept_facts = fit_prompt("Mây?", (heavy_first, short_second), three_facts)
    assert kept_sources == (heavy_first,)
    assert kept_facts == (three_facts[0],)
    assert (
        prompt_weight(build_messages("Mây?", kept_sources, kept_facts)[1].content)
        <= MAX_PROMPT_WEIGHT
    )


def test_fit_prompt_counts_500_char_question_and_page_title() -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, build_messages, fit_prompt, prompt_weight

    first = _source(1, "Ngắn.")
    base = prompt_weight(build_messages("?", (first, _source(2, "")), ())[1].content)
    second = _source(2, "a" * (MAX_PROMPT_WEIGHT - base - 100))

    assert fit_prompt("?", (first, second), ()) == ((first, second), ())
    assert fit_prompt("a" * 500, (first, second), ()) == ((first,), ())
    assert fit_prompt("?", (first, second), (), page_title="b" * 150) == ((first,), ())


_TEXT_UNIT = st.sampled_from(["a", "ệ", "中", "あ", "한", " "])
_PIECE = st.builds(
    lambda unit, count, tail: unit * count + tail,
    _TEXT_UNIT,
    st.integers(min_value=0, max_value=4500),
    st.text(alphabet="aệ中\n ", max_size=20),
)


@settings(max_examples=80, deadline=None)
@given(
    question=st.text(alphabet="aệ中? ", min_size=1, max_size=500),
    bodies=st.lists(_PIECE, min_size=0, max_size=8),
    facts=st.lists(_PIECE, min_size=0, max_size=5),
    page_title=st.one_of(st.none(), st.text(alphabet="aệ中 ", min_size=1, max_size=120)),
)
def test_fit_prompt_returns_a_prefix_that_fits_unless_only_first_source_is_left(
    question: str,
    bodies: list[str],
    facts: list[str],
    page_title: str | None,
) -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, build_messages, fit_prompt, prompt_weight

    sources = tuple(_source(number, body) for number, body in enumerate(bodies, 1))
    fact_tuple = tuple(facts)

    kept_sources, kept_facts = fit_prompt(question, sources, fact_tuple, page_title=page_title)

    assert kept_sources == sources[: len(kept_sources)]
    assert kept_facts == fact_tuple[: len(kept_facts)]
    if sources:
        assert len(kept_sources) >= 1
    if len(kept_facts) < len(fact_tuple):
        assert len(kept_sources) <= 1
    weight = prompt_weight(
        build_messages(question, kept_sources, kept_facts, page_title=page_title)[1].content
    )
    if weight > MAX_PROMPT_WEIGHT:
        assert len(kept_sources) == 1
        assert kept_facts == ()
    if len(kept_sources) < len(sources):
        next_weight = prompt_weight(
            build_messages(
                question, sources[: len(kept_sources) + 1], fact_tuple, page_title=page_title
            )[1].content
        )
        assert next_weight > MAX_PROMPT_WEIGHT
    if len(kept_facts) < len(fact_tuple):
        next_weight = prompt_weight(
            build_messages(
                question, kept_sources, fact_tuple[: len(kept_facts) + 1], page_title=page_title
            )[1].content
        )
        assert next_weight > MAX_PROMPT_WEIGHT
