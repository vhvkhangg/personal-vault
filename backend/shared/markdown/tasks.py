"""Show Obsidian's task markers as ☐ and ☑."""

from markdown_it import MarkdownIt
from markdown_it.rules_core import StateCore

_BOXES = {"[ ] ": "☐ ", "[x] ": "☑ ", "[X] ": "☑ "}


# Pattern: Plugin — only the shown text changes: `inline.content` keeps the links' offsets right.
def _tasks(state: StateCore) -> None:
    for index, inline in enumerate(state.tokens):
        if (
            inline.type != "inline"
            or not inline.children
            or [token.type for token in state.tokens[max(0, index - 2) : index]]
            != ["list_item_open", "paragraph_open"]
        ):
            continue
        first = inline.children[0]
        if first.type == "text" and (box := _BOXES.get(first.content[:4])):
            first.content = box + first.content[4:]


def tasks_plugin(md: MarkdownIt) -> None:
    # Before escapes are joined to the text: `\[ ] ` is not a marker.
    md.core.ruler.after("inline", "tasks", _tasks)
