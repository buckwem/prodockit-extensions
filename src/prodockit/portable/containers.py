# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""Identify native indentation-based containers for portable source checks."""

from __future__ import annotations

import re
from collections.abc import Collection
from typing import Any

_FENCE_INFO = re.compile(r"[\w+#.-]*")
_TITLED_FENCE_INFO = re.compile(r"""[\w+#.-]+[ \t]+title=(?:"[^"]*"|'[^']*')""")

_WRAPPER_ATTRIBUTE = r"""[ \t]+(?:class|id)=(?:"[^"<>]*"|'[^'<>]*')"""
_TAB_WRAPPER_OPEN = re.compile(
    rf"""<div(?:{_WRAPPER_ATTRIBUTE})*[ \t]+markdown=(?:"(?:1|block)"|'(?:1|block)')"""
    rf"""(?:{_WRAPPER_ATTRIBUTE})*[ \t]*>"""
)

_ORDERED_ITEM = re.compile(r"(?P<indent> *)[0-9]+\. +")

_CLASSES = r"[\w-]+(?: +[\w-]+)*"
_OPENINGS = {
    "admonition": re.compile(rf'!!! ?{_CLASSES}(?: +"(?P<title>.*?)")? *'),
    "pymdownx.details": re.compile(
        rf'\?{{3}}\+? ?(?:(?:{_CLASSES})? +"(?P<title>.*?)"|{_CLASSES}) *'
    ),
    "pymdownx.tabbed": re.compile(r'===(?:\+!?|!\+?)? +"(?P<title>.*?)" *'),
}


def _numbered_item_indent(state: Any, item: Any) -> int | None:
    if item is None or item.markup != ".":
        return None
    line = item.map[0]
    marker = _ORDERED_ITEM.match(state.src, state.bMarks[line], state.eMarks[line])
    return len(marker["indent"]) if marker is not None else None


def _is_numbered_list_block(state: Any, first: int, indent: int) -> bool:
    """Require a separate block at the native indentation of its numbered list item."""
    if not first or not state.isEmpty(first - 1):
        return False
    item = next(
        (token for token in reversed(state.tokens)
         if token.type == "list_item_open" and token.level == state.level - 1),
        None,
    )
    if item is None or item.map[0] >= first:
        return False
    marker_indent = _numbered_item_indent(state, item)
    return marker_indent is not None and indent == marker_indent + 4


def register_container_rule(parser: Any, extensions: Collection[str]) -> None:
    """Tokenise the body at native four-space indentation without rendering it."""
    openings = [(name, pattern) for name, pattern in _OPENINGS.items() if name in extensions]
    if not openings:
        return

    def container(state: Any, first: int, end: int, silent: bool) -> bool:
        indent = state.sCount[first]
        if (
            state.parentType == "blockquote" or state.level >= state.md.options.maxNesting - 3
        ):
            return False

        line = state.src[state.bMarks[first] + state.tShift[first]:state.eMarks[first]]
        for extension, pattern in openings:
            match = pattern.fullmatch(line)
            if match is not None:
                is_admonition = extension == "admonition"
                heading_title = extension == "pymdownx.details" and (
                    match["title"] or ""
                ).startswith("#")
                break
        else:
            return False
        if state.listIndent >= 0:
            if (
                extension not in {"admonition", "pymdownx.tabbed"}
                or not _is_numbered_list_block(state, first, indent)
            ):
                return False
        elif indent != state.blkIndent:
            return False
        if silent:
            return True

        last = first + 1
        while last < end and (state.isEmpty(last) or state.sCount[last] >= indent + 4):
            last += 1

        opening = state.push("pdk_container_open", "", 1)
        opening.map = [first, last]
        title = match["title"] or ""
        opening.meta = {"heading_title": heading_title, "extension": extension}
        if title:
            inline = state.push("inline", "", 0)
            inline.content = title
            inline.map = [first, first + 1]

        parent_type, block_indent, list_indent = state.parentType, state.blkIndent, state.listIndent
        state.listIndent = -1
        state.parentType = "pdk_container"
        state.blkIndent = indent + 4
        body_start = len(state.tokens)
        try:
            state.md.block.tokenize(state, first + 1, last)
        finally:
            state.blkIndent = block_indent
            state.listIndent = list_indent
            state.parentType = parent_type
        if is_admonition or extension == "pymdownx.tabbed":
            for token in state.tokens[body_start:]:
                direct_inline = token.type == "inline" and token.level == opening.level + 2
                direct_caption = token.type == "pdk_caption" and token.level == opening.level + 1
                if is_admonition and (direct_inline or direct_caption):
                    token.meta["admonition_indent"] = indent + 4
                elif extension == "pymdownx.tabbed" and (direct_inline or direct_caption):
                    token.meta["tab_indent"] = indent + 4
                elif (
                    extension == "pymdownx.tabbed"
                    and token.type == "list_item_open" and token.level == opening.level + 2
                    and _numbered_item_indent(state, token) == indent + 4
                ):
                    token.meta["tab_item_indent"] = indent + 8
        state.push("pdk_container_close", "", -1)
        state.line = last
        return True

    parser.block.ruler.before("paragraph", "pdk_container", container, {"alt": ["paragraph"]})


def is_aligned_fence(raw: str, marker: str, info: str, *, allow_title: bool) -> bool:
    """Recognise a closed literal fence that SuperFences also consumes."""
    lines = raw.splitlines()
    indent = lines[0].partition(marker)[0]
    info = info.strip()
    literal_header = _FENCE_INFO.fullmatch(info) is not None or (
        allow_title and _TITLED_FENCE_INFO.fullmatch(info) is not None
    )
    return (
        len(lines) >= 2
        and not indent.strip(" ")
        and literal_header
        and lines[-1].rstrip(" \t") == indent + marker
        and all(not line.strip() or line.startswith(indent) for line in lines[1:-1])
    )


def is_markdown_tab_wrapper(tokens: list[Any], index: int, raw: str) -> bool:
    """Qualify a standalone Markdown-enabled div around consecutive native tabs."""
    if _TAB_WRAPPER_OPEN.fullmatch(raw.rstrip(" \t\n")) is None:
        return False

    level = tokens[index].level
    index += 1
    tabs = 0
    while index < len(tokens):
        token = tokens[index]
        if token.level != level:
            return False
        if token.type == "html_block" and token.content.rstrip(" \t\n") == "</div>":
            return tabs > 0
        if token.type != "pdk_container_open" or token.meta.get("extension") != "pymdownx.tabbed":
            return False

        index += 1
        while index < len(tokens) and tokens[index].level > level:
            body = tokens[index]
            if body.type == "html_block" or any(
                child.type == "html_inline" for child in body.children or ()
            ):
                return False
            index += 1
        if (
            index == len(tokens)
            or tokens[index].type != "pdk_container_close"
            or tokens[index].level != level
        ):
            return False
        index += 1
        tabs += 1
    return False
