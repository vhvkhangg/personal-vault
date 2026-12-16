"""Read YAML nodes as JSON values without constructing YAML objects."""

from json import dumps

import yaml
from yaml.events import AliasEvent, CollectionStartEvent, ScalarEvent
from yaml.nodes import MappingNode, Node, ScalarNode, SequenceNode

type YamlValue = str | list[YamlValue] | dict[str, YamlValue] | None

_NOT_MAPPING = "Frontmatter không phải dạng “khóa: giá trị”."
_ANCHOR = "Frontmatter dùng &/* của YAML; app bỏ qua frontmatter này."
_SYNTAX = "Frontmatter lỗi ở dòng {line}."


def _value_text(value: YamlValue, *, empty_null: bool) -> str:
    if value is None and empty_null:
        return ""
    return value if isinstance(value, str) else dumps(value, ensure_ascii=False)


def frontmatter_text(frontmatter: dict[str, YamlValue], *, empty_null: bool = False) -> str:
    return "\n".join(
        f"{key}: "
        + (
            ", ".join(_value_text(item, empty_null=empty_null) for item in value)
            if isinstance(value, list)
            else _value_text(value, empty_null=empty_null)
        )
        for key, value in frontmatter.items()
    )


def _mapping(node: MappingNode) -> dict[str, YamlValue]:
    result: dict[str, YamlValue] = {}
    for key, value in node.value:
        if not isinstance(key, ScalarNode):
            raise ValueError
        result[key.value] = _value(value)
    return result


def _value(node: Node) -> YamlValue:
    if isinstance(node, ScalarNode):
        return None if node.tag == "tag:yaml.org,2002:null" else node.value
    if isinstance(node, SequenceNode):
        return [_value(item) for item in node.value]
    if isinstance(node, MappingNode):
        return _mapping(node)
    raise ValueError


def read_frontmatter(raw: str, first_line: int) -> tuple[dict[str, YamlValue], tuple[str, ...]]:
    try:
        for event in yaml.parse(raw, Loader=yaml.SafeLoader):
            if isinstance(event, AliasEvent) or (
                isinstance(event, ScalarEvent | CollectionStartEvent) and event.anchor is not None
            ):
                return {}, (_ANCHOR,)
        root = yaml.compose(raw, Loader=yaml.SafeLoader)
        if root is None:
            return {}, ()
        if isinstance(root, MappingNode):
            return _mapping(root), ()
    except yaml.MarkedYAMLError as error:
        mark = error.problem_mark
        # The reported position can be the end of the YAML block for an unfinished value.
        last_line = raw.count("\n")
        line = first_line + min(mark.line, last_line) if mark else first_line
        return {}, (_SYNTAX.format(line=line),)
    except RecursionError, yaml.YAMLError:
        return {}, (_SYNTAX.format(line=first_line),)
    except ValueError:
        pass
    return {}, (_NOT_MAPPING,)
