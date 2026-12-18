import re
from pathlib import Path

import pytest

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
