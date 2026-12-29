"""Move the footnotes a page refers to behind its text, each link still knowing its line."""

from collections import defaultdict

from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore
from markdown_it.rules_inline import StateInline
from markdown_it.token import Token
from mdit_py_plugins.footnote import footnote_plugin
from mdit_py_plugins.footnote.index import footnote_def, footnote_inline, footnote_ref

from shared.markdown.wikilinks import with_offset

_LONGEST_LABEL = 1_000


def _take_definitions(tokens: list[Token]) -> tuple[list[Token], dict[str, list[Token]]]:
    text: list[Token] = []
    definitions: dict[str, list[Token]] = {}
    # A definition can stand inside another one; both are notes of their own. Definitions of one
    # label, as in a page joined from two chapters, are one note with all their texts.
    around = [text]
    for token in tokens:
        if token.type == "footnote_reference_open":
            around.append(definitions.setdefault(token.meta["label"], []))
        elif token.type == "footnote_reference_close":
            around.pop()
        else:
            around[-1].append(token)
    return text, definitions


def _inline_note(children: list[Token], content: str, line: int) -> list[Token]:
    lines = [line, line + content.count("\n") + 1]
    return [
        Token("paragraph_open", "p", 1, block=True),
        Token("inline", "", 0, map=lines, children=children, content=content, block=True),
        Token("paragraph_close", "p", -1, block=True),
    ]


def _references(tokens: list[Token]) -> list[tuple[Token, int]]:
    """Each reference with the line it is on; one in the alt text of an image is not shown."""
    found: list[tuple[Token, int]] = []
    for inline in tokens:
        if inline.type != "inline" or inline.map is None:
            continue
        line, counted = inline.map[0], 0
        for child in inline.children or ():
            if child.type != "footnote_ref":
                continue
            if "offset" in child.meta:
                line += inline.content.count("\n", counted, child.meta["offset"])
                counted = child.meta["offset"]
            found.append((child, line))
    return found


# The plugin's own move loses text around a nested definition, gives inline notes no line, and
# keeps notes that only a left-out definition mentions.
def _move_to_end(state: StateCore) -> None:
    if "footnotes" not in state.env:
        return
    state.tokens, definitions = _take_definitions(state.tokens)
    written = state.env["footnotes"]["list"]
    notes: dict[int, list[Token]] = {}
    references: dict[int, list[Token]] = defaultdict(list)
    unread = [state.tokens]
    for tokens in unread:  # grows: a note can refer to more notes
        for reference, line in _references(tokens):
            number = reference.meta["id"]
            references[number].append(reference)
            if number in notes:
                continue
            note = written[number]
            notes[number] = (
                _inline_note(note["tokens"], note["content"], line)
                if "tokens" in note
                else definitions[note["label"]]
            )
            unread.append(notes[number])
    if not notes:
        return
    state.tokens.append(Token("footnote_block_open", "", 1))
    for position, (number, tokens) in enumerate(notes.items()):
        backs = []
        for again, reference in enumerate(references[number]):
            place = {"id": position, "subId": again}
            reference.meta.update(place)
            backs.append(Token("footnote_anchor", "", 0, meta=place))
        end = len(tokens)
        if tokens and tokens[-1].type == "paragraph_close":
            end -= 1
        state.tokens.append(Token("footnote_open", "", 1, meta={"id": position}))
        state.tokens += [*tokens[:end], *backs, *tokens[end:]]
        state.tokens.append(Token("footnote_close", "", -1))
    state.tokens.append(Token("footnote_block_close", "", -1))


def _reference(state: StateInline, silent: bool) -> bool:
    # The plugin looks for `]` sign by sign from every `[^`: minutes on a long run of them.
    if not state.src.startswith("[^", state.pos) or "footnotes" not in state.env:
        return False
    label = state.pos + 2
    end = state.src.find("]", label, min(state.posMax, label + _LONGEST_LABEL + 1))
    if end < 0 or f":{state.src[label:end]}" not in state.env["footnotes"]["refs"]:
        return False
    # Markdown-it gives up a link when a rule takes a `[` in its text while it looks for the end.
    # Leave the brackets to it, unless the label holds signs that would lead it past its end.
    if silent and state.md.helpers.parseLinkLabel(state, state.pos) == end:
        return False
    return footnote_ref(state, silent)


def footnotes_plugin(md: MarkdownIt) -> None:
    md.use(footnote_plugin, move_to_end=False)
    # As the plugin has it, and also right under a quote, a callout or a table.
    md.block.ruler.at(
        "footnote_def", footnote_def, {"alt": ["paragraph", "reference", "blockquote"]}
    )
    md.inline.ruler.at("footnote_inline", with_offset(footnote_inline, "footnote_ref"))
    md.inline.ruler.at("footnote_ref", _reference)
    md.core.ruler.after("inline", "footnotes", _move_to_end)
