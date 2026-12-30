import unicodedata

from hypothesis import given
from hypothesis import strategies as st

from shared.text import (
    counted_number,
    has_cjk,
    has_letter_or_digit,
    normalize_name,
    vietnamese_sort_key,
)


def test_a_number_in_a_sentence_has_dots_between_its_thousands() -> None:
    assert [counted_number(value) for value in (0, 340, 1200, 1234567)] == [
        "0", "340", "1.200", "1.234.567",
    ]  # fmt: skip


def test_case_punctuation_and_spaces_do_not_matter() -> None:
    assert normalize_name("  Đấu   Phá Thương Khung!! ") == "đấu phá thương khung"
    assert normalize_name("ĐẤU-PHÁ, thương khung") == "đấu phá thương khung"


def test_vietnamese_diacritics_are_kept() -> None:
    assert normalize_name("Ma đạo") != normalize_name("Ma dao")


def test_composed_and_decomposed_vietnamese_are_the_same() -> None:
    composed = unicodedata.normalize("NFC", "Thiên Quan Tứ Phúc")
    decomposed = unicodedata.normalize("NFD", "Thiên Quan Tứ Phúc")
    assert composed != decomposed
    assert normalize_name(composed) == normalize_name(decomposed)


def test_chinese_full_width_punctuation_is_removed() -> None:
    assert normalize_name("《斗罗大陆》！") == "斗罗大陆"  # noqa: RUF001 - full-width punctuation on purpose


def test_simplified_and_traditional_chinese_stay_different() -> None:
    assert normalize_name("斗罗大陆") != normalize_name("鬥羅大陸")


def test_invisible_characters_are_removed() -> None:
    assert normalize_name("斗\u200b罗大陆") == "斗罗大陆"  # zero-width space
    assert normalize_name("Ma\u00adđạo") == "mađạo"  # soft hyphen


def test_has_letter_or_digit() -> None:
    assert has_letter_or_digit("a")
    assert has_letter_or_digit("7")
    assert has_letter_or_digit("斗")
    assert not has_letter_or_digit("\u0301")
    assert not has_letter_or_digit("")


def test_has_cjk() -> None:
    assert has_cjk("斗罗")
    assert has_cjk("나 혼자만 레벨업")
    assert has_cjk("ワンピース")
    assert not has_cjk("Đấu Phá Thương Khung")


@given(st.text(max_size=60))
def test_normalising_twice_changes_nothing(text: str) -> None:
    once = normalize_name(text)
    assert normalize_name(once) == once


@given(st.text(max_size=60))
def test_result_is_trimmed_lower_case_nfc(text: str) -> None:
    result = normalize_name(text)
    assert result == result.strip()
    assert "  " not in result
    assert result == unicodedata.normalize("NFC", result)
    # Case-folded up to NFC: casefold() decomposes a few Greek letters (U+1FD6 becomes
    # iota + U+0342), so such a string has no form both NFC and casefold-stable; the
    # invariant is the one normalize_name keeps, NFC after casefold.
    assert unicodedata.normalize("NFC", result.casefold()) == result


# --- Vietnamese alphabet order (docs/modules/vault.md → Slice 8) ----------------------


def test_vietnamese_order_puts_letters_with_marks_after_their_base() -> None:
    names = ["Ecuador", "Đức", "Dominica", "Ấn Độ", "Anh", "Ă", "Zimbabwe", "Ô-man", "Oman"]
    assert sorted(names, key=vietnamese_sort_key) == [
        "Anh", "Ă", "Ấn Độ", "Dominica", "Đức", "Ecuador", "Oman", "Ô-man", "Zimbabwe",
    ]  # fmt: skip


def test_tone_marks_only_break_ties() -> None:
    assert sorted(["mả", "mà", "ma", "má", "mạ", "mã", "mai"], key=vietnamese_sort_key) == [
        "ma", "mà", "mả", "mã", "má", "mạ", "mai",
    ]  # fmt: skip


def test_case_and_composition_do_not_change_the_order() -> None:
    decomposed = unicodedata.normalize("NFD", "Việt Nam")
    assert vietnamese_sort_key("việt nam") == vietnamese_sort_key(decomposed)
