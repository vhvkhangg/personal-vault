"""Build Ollama messages and split model output into text and citation numbers."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol
from unicodedata import normalize

from apps.assistant.adapters import ChatMessage
from apps.reader.sources import IDEAVERSE_KEY

SYSTEM_PROMPT = (
    "Bạn là trợ lý đọc kho ghi chú cá nhân của tôi. Chỉ trả lời bằng thông tin trong các nguồn "
    "được đánh số và phần “Dữ kiện tra cứu” bên dưới; không dùng hiểu biết riêng, kể cả về "
    "Overlord hay về truyện, phim có thật. Sau mỗi ý, ghi số nguồn trong ngoặc vuông, ví dụ [2]. "
    "Nguồn ghi “chưa canon” là ý tưởng chưa chốt: nếu dùng thì nói rõ là chưa canon. "
    "Nếu các nguồn không đủ để trả lời, chỉ viết: Không tìm thấy trong nguồn. Trả lời bằng "
    "tiếng Việt, ngắn gọn, văn bản thường, không dùng markdown."
)
_THINKING = re.compile(r"<think>.*?(?:</think>|\Z)", re.DOTALL | re.IGNORECASE)
_THINKING_END = re.compile(r"</think>", re.IGNORECASE)
_CITATION = re.compile(r"\[(\s*[0-9]+(?:\s*,\s*[0-9]+)*\s*)\]")
# Roughly 1 token per CJK character (weight 3) and 3 characters per token otherwise (weight 1),
# leaving room in NUM_CTX for the system prompt and the answer.
MAX_PROMPT_WEIGHT = 12_500
_CJK_START = "\u2e80"


class Canon(StrEnum):
    CANON = "canon"
    NOT_CANON = "not_canon"


def canon_of(source_key: str, folder: str) -> Canon | None:
    if source_key != IDEAVERSE_KEY:
        return Canon.CANON
    match normalize("NFC", folder.partition("/")[0]).casefold():
        case "core":
            return Canon.CANON
        case "ideas" | "sandbox":
            return Canon.NOT_CANON
        case _:
            return None


class _PromptSource(Protocol):
    @property
    def number(self) -> int: ...
    @property
    def title(self) -> str: ...
    @property
    def path(self) -> str: ...
    @property
    def location(self) -> str: ...
    @property
    def body(self) -> str: ...
    @property
    def canon(self) -> Canon: ...


def prompt_weight(text: str) -> int:
    return sum(3 if character >= _CJK_START else 1 for character in text)


def _user_message(
    question: str,
    sources: Sequence[_PromptSource],
    facts: Sequence[str],
    *,
    page_title: str | None = None,
) -> str:
    blocks = ["Nguồn:"]
    for source in sources:
        path = f" \u203a {source.path}" if source.path else ""
        canon = ", chưa canon" if source.canon is Canon.NOT_CANON else ""
        blocks.append(
            f"[{source.number}] {source.title}{path} — {source.location}{canon}\n{source.body}"
        )
    if facts:
        blocks.append("Dữ kiện tra cứu:\n- " + "\n- ".join(facts))
    if page_title is not None:
        blocks.append(f"Trang đang hỏi: {page_title}")
    blocks.append(f"Câu hỏi: {question}")
    return "\n\n".join(blocks)


def fit_prompt[S: _PromptSource](
    question: str,
    sources: Sequence[S],
    facts: Sequence[str],
    *,
    page_title: str | None = None,
) -> tuple[tuple[S, ...], tuple[str, ...]]:
    kept_sources = list(sources)
    kept_facts = list(facts)
    while (
        len(kept_sources) > 1
        and prompt_weight(_user_message(question, kept_sources, kept_facts, page_title=page_title))
        > MAX_PROMPT_WEIGHT
    ):
        kept_sources.pop()
    while (
        kept_facts
        and prompt_weight(_user_message(question, kept_sources, kept_facts, page_title=page_title))
        > MAX_PROMPT_WEIGHT
    ):
        kept_facts.pop()
    return tuple(kept_sources), tuple(kept_facts)


def build_messages(
    question: str,
    sources: Sequence[_PromptSource],
    facts: Sequence[str],
    *,
    page_title: str | None = None,
    system: str = SYSTEM_PROMPT,
) -> list[ChatMessage]:
    return [
        ChatMessage("system", system),
        ChatMessage("user", _user_message(question, sources, facts, page_title=page_title)),
    ]


@dataclass(frozen=True)
class AnswerText:
    parts: tuple[str | int, ...]
    cited: frozenset[int]


def parse_answer(text: str, count: int) -> AnswerText:
    text = _THINKING.sub("", text)
    text = _THINKING_END.split(text)[-1]
    parts: list[str | int] = []
    cited: set[int] = set()
    cursor = 0
    plain = ""
    valid = {str(n): n for n in range(1, count + 1)}
    for match in _CITATION.finditer(text):
        plain += text[cursor : match.start()]
        cursor = match.end()
        marks = [
            valid[digits]
            for token in match[1].split(",")
            if (digits := token.strip().lstrip("0")) in valid
        ]
        if marks:
            if plain:
                parts.append(plain)
                plain = ""
            parts.extend(marks)
            cited.update(marks)
    plain += text[cursor:]
    if plain:
        parts.append(plain)
    return AnswerText(tuple(parts), frozenset(cited))
