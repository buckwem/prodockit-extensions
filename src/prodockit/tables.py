# Copyright (c) 2026 Mark Buckwell and contributors
# SPDX-License-Identifier: MIT

"""prodockit.tables: percentage or fixed column widths on a Markdown table,
via a ``width`` attribute already attachable to a header cell with
``attr_list`` - e.g. ``| Name {: width="30%" } | Description |``.

Builds on Python-Markdown's own ``tables`` extension (auto-enabled if not
already present, the same way ``prodockit.refs`` auto-enables
``prodockit.headings``) - this extension only ever adds a ``<colgroup>`` to
a table that already has at least one width-attributed header cell; a table
with none is left completely untouched.

Column widths beyond what's explicitly given are deliberately *not* computed
here. With ``table-layout: fixed`` (see the ``prodockit-table-sized`` CSS hook
below), a browser or WeasyPrint gives an explicitly widthed column its width
and splits whatever remains evenly across unmarked columns. The one exception
is a width on a merged heading: that is a total for the columns it spans, so
the extension divides it between them in proportion to their longest
unmerged cell text. The extension also refuses an unmistakable pipe table
whose header and delimiter row widths disagree, which Python-Markdown would
otherwise publish silently as prose.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as etree
from collections.abc import Callable, Iterable, Sequence
from decimal import Decimal, InvalidOperation

from markdown import Markdown
from markdown.extensions import Extension
from markdown.extensions.attr_list import get_attrs_and_remainder
from markdown.extensions.tables import TableExtension
from markdown.preprocessors import Preprocessor
from markdown.treeprocessors import Treeprocessor

from prodockit._zensical import page_source

SIZED_TABLE_CLASS = "prodockit-table-sized"

#: Set by ``{: .compact }`` on any header cell. A dense table - many
#: columns, most of them short - is held wide by the theme's own
#: ``min-width: 5rem`` on every header cell and by a generous 1.25em of
#: horizontal padding, and overflows whatever its content is. Measured on
#: a real 14-column table against 1009px of A4 landscape: 1586.7px as
#: shipped, 1190.7px with the minimum dropped, 993.1px with the padding
#: tightened as well - so neither is enough on its own, and this turns off
#: both together (prodockit-extensions#489).
COMPACT_TABLE_CLASS = "prodockit-table-compact"

#: The class an author writes, before it is moved to the table.
COMPACT_MARKER = "compact"

#: Written ``{: .header }`` on a cell of a body row, to say that the row
#: belongs in the header. A Markdown table has exactly one header row and
#: no syntax for a second, so a table whose heading needs two lines has
#: to fake one - and a faked header does not repeat when the table breaks
#: across pages, because only what is inside ``<thead>`` repeats. Moving
#: the row into ``<thead>`` is the whole fix: WeasyPrint already repeats
#: a multi-row header, spans and all (prodockit-extensions#474).
HEADER_MARKER = "header"

#: Set on a header cell whose text is turned on its side, and on the span
#: that turns it. Rotation is the only way a wide table's headings stop
#: deciding its width - but `transform` does not affect layout, so the
#: column has to be given a width as well, which is why `rotate` without
#: `width` is refused rather than rendered.
ROTATE_CLASS = "prodockit-rotate"

#: The angles worth having. Anything else gives a heading nobody can read
#: and a row height nobody can predict.
ROTATE_ANGLES = (90, 270)

#: Cell-level header shading controls. Header cells are shaded by default;
#: ``{: shade="off" }`` removes it from one cell, while a percentage applies
#: an explicit strength to either a header or body cell.
SHADED_CELL_CLASS = "prodockit-table-cell-shaded"
UNSHADED_CELL_CLASS = "prodockit-table-cell-unshaded"
SHADE_PROPERTY = "--prodockit-table-cell-shade"

#: Stable CSS hooks emitted for the public ``valign`` authoring convention.
#: The raw attribute is deliberately consumed: ``valign`` is obsolete HTML,
#: while these classes give the website and PDF one normalized contract.
VALIGN_CLASSES = {
    "top": "prodockit-table-cell-valign-top",
    "middle": "prodockit-table-cell-valign-middle",
    "bottom": "prodockit-table-cell-valign-bottom",
}

DELIMITER_ROW = re.compile(r"^\|\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)+\|$")

_ATTRIBUTE_LIST = re.compile(r"(?<!\\)\{:\s*(?P<body>[^{}\n]*?)\s*\}")
_INLINE_CODE = re.compile(r"(?<!\\)(`+).*?\1")
_FENCE = re.compile(r"^[ ]{0,3}(?P<marker>`{3,}|~{3,})")
_ATTRIBUTE_NAME = re.compile(r"[A-Za-z_:][A-Za-z0-9_.:-]*\Z")
_TABLE_ATTRIBUTES = {"colspan", "rowspan", "width", "rotate", "height", "shade", "valign"}
_TABLE_CLASSES = {HEADER_MARKER, COMPACT_MARKER}


class TableError(ValueError):
    """A table that cannot be built as asked.

    Raised rather than rendered approximately: a heading rotated inside a
    full-width column looks like the feature worked, and a silent wrong
    answer is the failure this project keeps meeting.
    """


def _without_html_comments(line: str, in_comment: bool) -> tuple[str, bool]:
    """Mask comments without changing the source line's character offsets."""
    visible = list(line)
    position = 0
    while position < len(line):
        if in_comment:
            end = line.find("-->", position)
            stop = len(line) if end < 0 else end + 3
            visible[position:stop] = " " * (stop - position)
            if end < 0:
                return "".join(visible), True
            position = stop
            in_comment = False
            continue
        start = line.find("<!--", position)
        if start < 0:
            break
        visible[start : start + 4] = " " * 4
        position = start + 4
        in_comment = True
    return "".join(visible), in_comment


def _uses_table_convention(attrs: Iterable[tuple[str, str | None] | list[str]]) -> bool:
    return any(
        key in _TABLE_ATTRIBUTES or (key == "." and value in _TABLE_CLASSES)
        for key, value in attrs
    )


def _attribute_location(md: Markdown, line_number: int) -> str:
    source = page_source(md)
    return f"{source}:{line_number}" if source else f"line {line_number}"


def validate_table_attributes(
    lines: Sequence[str], location: Callable[[int], str]
) -> None:
    """Reject malformed Prodockit cell attributes with caller-supplied locations."""
    fence: tuple[str, int] | None = None
    in_comment = False
    for line_number, original in enumerate(lines, start=1):
        fence_match = _FENCE.match(original)
        if fence is not None:
            if fence_match is not None:
                marker = fence_match.group("marker")
                if marker[0] == fence[0] and len(marker) >= fence[1]:
                    fence = None
            continue
        if fence_match is not None:
            marker = fence_match.group("marker")
            fence = (marker[0], len(marker))
            continue
        if original.startswith(("    ", "\t")):
            continue
        line, in_comment = _without_html_comments(original, in_comment)
        stripped = line.strip()
        if not (stripped.startswith("|") and stripped.endswith("|")):
            continue
        line = _INLINE_CODE.sub(lambda match: " " * len(match.group(0)), line)
        for match in _ATTRIBUTE_LIST.finditer(line):
            body = match.group("body")
            attrs, remainder = get_attrs_and_remainder(body)
            if not _uses_table_convention(attrs):
                continue
            if match.start() and not line[match.start() - 1].isspace():
                raise TableError(
                    f"{location(line_number)}: missing space before Prodockit table attribute "
                    "list; insert a space before '{:'"
                )
            invalid = next(
                (
                    key
                    for key, _value in attrs
                    if key != "." and _ATTRIBUTE_NAME.fullmatch(key) is None
                ),
                None,
            )
            quotes_are_unbalanced = body.count('"') % 2 or body.count("'") % 2
            if invalid is not None or remainder.strip() or quotes_are_unbalanced:
                detail = (
                    f"unexpected token {invalid!r}"
                    if invalid is not None
                    else "unbalanced quote"
                )
                raise TableError(
                    f"{location(line_number)}: malformed Prodockit table attribute list "
                    f"({detail}); remove the stray token or complete the quoted value"
                )


class MalformedTableAttributePreprocessor(Preprocessor):
    """Check original attributes before ``attr_list`` hides them."""

    def run(self, lines: list[str]) -> list[str]:
        validate_table_attributes(lines, lambda line: _attribute_location(self.md, line))
        return lines


class TableWidthTreeprocessor(Treeprocessor):
    """Turns a header cell's ``width`` attribute (set via ``attr_list``, e.g.
    ``{: width="30%" }``) into a ``<colgroup>`` entry for that column,
    leaving the actual column-width math to CSS's own ``table-layout: fixed``
    algorithm rather than computing it here.

    Runs at a lower priority than 'attr_list' (registered at 8) so it always
    sees whatever ``width`` attr_list already assigned to a header cell,
    rather than racing it.
    """

    def run(self, root: etree.Element) -> None:
        for table in root.iter("table"):
            header_row = table.find("./thead/tr")
            if header_row is None:
                continue
            # Before anything reads the header: a promoted row is part of
            # it, and may carry the width or the compact marker itself.
            _promote_header_rows(table)
            _apply_spans(table)
            headers = [c for row in table.findall("./thead/tr") for c in row]
            _apply_compact(table, headers)
            _apply_rotation(headers)
            _apply_cell_shading(table)
            _apply_cell_vertical_alignment(table)
            widths = _column_widths(table)
            if not widths:
                continue
            colgroup = etree.Element("colgroup")
            for width in widths:
                col = etree.SubElement(colgroup, "col")
                if width:
                    col.set("style", f"width: {width};")
            table.insert(0, colgroup)
            _add_class(table, SIZED_TABLE_CLASS)


def _paragraph_source(element: etree.Element) -> str:
    """Reconstructs a paragraph while masking pipes inside inline code.

    Python-Markdown's table parser ignores pipes between matching backticks.
    By this stage inline processing has replaced those spans with ``<code>``
    elements, so retaining their text would make a cell containing ``a | b``
    look like two cells and could hide the real mismatch.
    """
    parts = [element.text or ""]
    for child in element:
        if child.tag == "code":
            parts.append("".join(child.itertext()).replace("|", ""))
        else:
            parts.append(_paragraph_source(child))
        parts.append(child.tail or "")
    return "".join(parts)


class MalformedTableTreeprocessor(Treeprocessor):
    """Refuses an attempted pipe table that Python-Markdown left as prose.

    The normal table treeprocessor cannot see this failure: unequal header
    and delimiter widths make the upstream blockprocessor decline the whole
    block before a ``<table>`` exists. A remaining paragraph is considered an
    attempted table only when every non-empty line has both pipe borders and
    one line is unmistakably a Markdown delimiter row. Fenced and indented
    examples are ``<pre>`` elements, so they never enter this check.
    """

    def run(self, root: etree.Element) -> None:
        for paragraph in root.iter("p"):
            source = _paragraph_source(paragraph)
            lines = [line.strip() for line in source.splitlines() if line.strip()]
            if len(lines) < 2 or not all(
                line.startswith("|") and line.endswith("|") for line in lines
            ):
                continue
            delimiter = next((line for line in lines if DELIMITER_ROW.fullmatch(line)), None)
            if delimiter is None:
                continue
            header_cells = lines[0].count("|") - 1
            delimiter_cells = delimiter.count("|") - 1
            if header_cells == delimiter_cells:
                continue
            detail = "every row must declare the same number of cells"
            span = re.search(r"\bcolspan\s*=\s*[\"']?(\d+)", source)
            if span is not None and int(span.group(1)) > 1:
                count = int(span.group(1))
                detail = (
                    f"a colspan={count} cell still needs {count - 1} empty "
                    f"placeholder cell{'s' if count != 2 else ''} after it"
                )
            raise TableError(
                f"row 1 declares {header_cells} cells but the delimiter row declares "
                f"{delimiter_cells} - {detail}"
            )


def _promote_header_rows(table: etree.Element) -> None:
    """Moves rows marked ``{: .header }`` out of the body and into the head.

    Only the leading run of them: a header is the top of a table, and a
    marked row further down is a mistake worth leaving visible rather
    than quietly re-ordering the table around.

    The cells become ``<th>``. That is what makes the row repeat - a
    browser and WeasyPrint alike repeat everything in ``<thead>`` when a
    table breaks across pages, which is the whole point of the marker
    (prodockit-extensions#474).
    """
    head, body = table.find("thead"), table.find("tbody")
    if head is None or body is None:
        return
    for row in list(body):
        cells = list(row)
        marked = [c for c in cells if HEADER_MARKER in (c.get("class") or "").split()]
        if not marked:
            break  # the leading run has ended
        for cell in marked:
            rest = [c for c in (cell.get("class") or "").split() if c != HEADER_MARKER]
            if rest:
                cell.set("class", " ".join(rest))
            else:
                del cell.attrib["class"]
        for cell in cells:
            cell.tag = "th"
        body.remove(row)
        head.append(row)


def _span(cell: etree.Element, name: str) -> int:
    """A cell's colspan/rowspan as a number, defaulting to one."""
    try:
        value = int(cell.get(name, "1"))
    except ValueError as error:
        raise TableError(
            f"{name} must be a whole number, not {cell.get(name)!r}"
        ) from error
    if value < 1:
        raise TableError(f"{name} must be at least 1, not {value}")
    return value


def _positioned_cells(
    rows: list[etree.Element],
) -> tuple[list[tuple[etree.Element, int, int]], int]:
    """Place cells on their physical columns, accounting for both spans."""
    covered: dict[int, set[int]] = {}
    positioned: list[tuple[etree.Element, int, int]] = []
    column_count = 0
    for row_number, row in enumerate(rows):
        column = 0
        for cell in row:
            while column in covered.get(row_number, set()):
                column += 1
            across, down = _span(cell, "colspan"), _span(cell, "rowspan")
            positioned.append((cell, column, across))
            for offset in range(1, down):
                covered.setdefault(row_number + offset, set()).update(
                    range(column, column + across)
                )
            column += across
            column_count = max(column_count, column)
        if covered.get(row_number):
            column_count = max(column_count, max(covered[row_number]) + 1)
    return positioned, column_count


def _cell_text_weight(cell: etree.Element) -> int:
    """Approximate the layout pressure of a cell without rendering it."""
    return len(" ".join("".join(cell.itertext()).split()))


def _column_text_weights(table: etree.Element, column_count: int) -> list[int]:
    """Find the longest unmerged text in each physical table column."""
    rows = [row for section in table for row in section if row.tag == "tr"]
    positioned, _count = _positioned_cells(rows)
    weights = [0] * column_count
    for cell, column, across in positioned:
        if across == 1 and column < column_count:
            weights[column] = max(weights[column], _cell_text_weight(cell))
    return [weight or 1 for weight in weights]


WIDTH_VALUE = re.compile(
    r"(?P<number>[+-]?(?:\d+(?:\.\d*)?|\.\d+))(?P<unit>%|[A-Za-z]+)"
)


def _format_width(value: Decimal, unit: str) -> str:
    rendered = format(value.normalize(), "f")
    return f"{'0' if rendered in {'-0', ''} else rendered}{unit}"


def _split_width(width: str, weights: list[int]) -> list[str]:
    """Split one merged-cell width while preserving its CSS unit and total."""
    match = WIDTH_VALUE.fullmatch(width.strip())
    if match is None:
        raise TableError(
            f"width {width!r} on a colspan cell cannot be divided; "
            "use a number followed by a CSS unit, such as 60%, 12rem or 240px"
        )
    total = Decimal(match.group("number"))
    unit = match.group("unit")
    weight_total = sum(weights)
    remaining = total
    shares: list[Decimal] = []
    precision = Decimal("0.000001")
    for weight in weights[:-1]:
        share = (total * weight / weight_total).quantize(precision)
        shares.append(share)
        remaining -= share
    shares.append(remaining)
    return [_format_width(share, unit) for share in shares]


def _column_widths(table: etree.Element) -> list[str | None]:
    """Resolve width attributes from every header row onto physical columns."""
    rows = table.findall("./thead/tr")
    positioned, column_count = _positioned_cells(rows)
    declarations = [item for item in positioned if item[0].get("width")]
    if not declarations:
        return []

    widths: list[str | None] = [None] * column_count
    owners: list[etree.Element | None] = [None] * column_count

    # A one-column declaration is exact, whichever header row contains it.
    for cell, column, across in declarations:
        if across != 1:
            continue
        width = cell.get("width")
        assert width is not None
        if widths[column] is not None and widths[column] != width:
            raise TableError(
                f"column {column + 1} has conflicting widths "
                f"{widths[column]!r} and {width!r} in its header rows"
            )
        widths[column] = width
        owners[column] = cell

    text_weights = _column_text_weights(table, column_count)
    for cell, column, across in declarations:
        if across == 1:
            continue
        end = column + across
        conflicts = [index + 1 for index in range(column, end) if owners[index] is not None]
        if conflicts:
            listed = ", ".join(map(str, conflicts))
            raise TableError(
                f"width on a colspan={across} header overlaps width declarations "
                f"on column{'s' if len(conflicts) != 1 else ''} {listed}; "
                "set the group width or its individual column widths, not both"
            )
        width = cell.get("width")
        assert width is not None
        shares = _split_width(width, text_weights[column:end])
        for offset, share in enumerate(shares):
            target = column + offset
            if owners[target] is not None:
                raise TableError("overlapping colspan width declarations")
            widths[target] = share
            owners[target] = cell

    for cell, _column, _across in declarations:
        del cell.attrib["width"]
    return widths


def _is_placeholder(cell: etree.Element) -> bool:
    """Whether a cell is the empty filler a merged cell leaves behind.

    Only an empty one. A placeholder with text in it is somebody's
    content, and dropping it silently would be worse than the ragged row
    it causes - so it is left alone, where it shows up immediately.
    """
    return not (cell.text or "").strip() and len(cell) == 0


def _apply_spans(table: etree.Element) -> None:
    """Removes the placeholder cells a merged cell leaves behind.

    `attr_list` already turns ``{: colspan=2 }`` into a real attribute -
    nothing here translates it. What it cannot do is drop the cells the
    span now covers, and a pipe table has to keep its columns even to
    parse at all, so the author writes them empty:

        | Item {: rowspan=2 } | Measured {: colspan=2 } | | Note |

    Left in place they push the row wider than the header, and the table
    comes out ragged (prodockit-extensions#474).
    """
    rows = [row for section in table for row in section if row.tag == "tr"]

    # A colspan swallows the cells written after it, on its own row.
    for row in rows:
        for cell in list(row):
            extra = _span(cell, "colspan") - 1
            while extra > 0:
                cells = list(row)
                index = cells.index(cell) + 1
                if index >= len(cells) or not _is_placeholder(cells[index]):
                    break
                row.remove(cells[index])
                extra -= 1

    # A rowspan swallows one cell in each row below, at its own column.
    # Column positions have to account for spans already reaching into
    # the row from above, which is what `covered` tracks.
    covered: dict[int, set[int]] = {}
    for r, row in enumerate(rows):
        column = 0
        for cell in list(row):
            while column in covered.get(r, set()):
                column += 1
            across, down = _span(cell, "colspan"), _span(cell, "rowspan")
            for dr in range(1, down):
                covered.setdefault(r + dr, set()).update(
                    range(column, column + across)
                )
                below = rows[r + dr] if r + dr < len(rows) else None
                if below is None:
                    continue
                # The cell sitting where this span lands, if it is filler.
                position = 0
                for other in list(below):
                    while position in covered.get(r + dr, set()) and position < column:
                        position += 1
                    if position == column and _is_placeholder(other):
                        below.remove(other)
                        break
                    position += _span(other, "colspan")
            column += across


def _apply_rotation(cells: list[etree.Element]) -> None:
    """Turns a header cell's text on its side.

    `transform` is the only thing that rotates text in both outputs -
    WeasyPrint ignores `writing-mode` entirely, silently, and the column
    still narrows if a width is set, so the heading looks merely wrapped
    rather than broken.

    But `transform` never affects layout: a rotated box occupies its
    unrotated space. So rotation alone cannot narrow a column, and
    `rotate` without `width` is refused - that combination renders a
    rotated heading in a full-width column, which looks like it worked
    (prodockit-extensions#474).
    """
    for cell in cells:
        raw = cell.get("rotate")
        if raw is None:
            continue
        try:
            angle = int(raw)
        except ValueError as error:
            raise TableError(f"rotate must be a whole number, not {raw!r}") from error
        if angle not in ROTATE_ANGLES:
            raise TableError(
                f"rotate must be one of {', '.join(map(str, ROTATE_ANGLES))}, not {angle} - "
                "270 reads bottom-to-top and 90 top-to-bottom, and any other angle "
                "gives a heading nobody can read and a row height nobody can predict"
            )
        if not cell.get("width"):
            raise TableError(
                f'rotate={angle} needs a width on the same cell, e.g. '
                f'{{: rotate={angle} width="1.6em" }} - rotating the text does not '
                "narrow the column on its own, because a rotated box still takes up "
                "the space it would have taken unrotated"
            )
        height = cell.get("height")
        del cell.attrib["rotate"]
        if height is not None:
            del cell.attrib["height"]

        # The text moves into a span: the cell keeps its place in the
        # table's grid, and only its content turns.
        span = etree.Element("span")
        span.set("class", ROTATE_CLASS)
        style = f"transform: rotate({angle}deg);"
        if height:
            # Pre-rotation width is post-rotation height, so this is what
            # a long heading wraps against.
            style += f" width: {height};"
        span.set("style", style)
        span.text = cell.text
        cell.text = None
        for child in list(cell):
            cell.remove(child)
            span.append(child)
        cell.append(span)

        _add_class(cell, ROTATE_CLASS)
        cell_style = cell.get("style", "")
        if height:
            cell_style += f" height: {height};"
        cell.set("style", cell_style.strip())


def _add_class(element: etree.Element, name: str) -> None:
    """Adds a class without disturbing any already there."""
    classes = (element.get("class") or "").split()
    if name not in classes:
        element.set("class", " ".join([*classes, name]))


def _apply_cell_shading(table: etree.Element) -> None:
    """Turns a cell's ``shade`` attribute into stable CSS hooks.

    ``off`` suppresses the normal header shade. A percentage supplies a
    custom shade for a header or body cell. The raw authoring attribute is
    removed so generated HTML remains valid and the website and PDF can each
    provide the appropriate light/dark colour behind the shared opacity.
    """
    for cell in table.iter():
        if cell.tag not in {"th", "td"} or "shade" not in cell.attrib:
            continue
        raw = cell.attrib.pop("shade").strip().lower()
        if raw == "off":
            _add_class(cell, UNSHADED_CELL_CLASS)
            continue
        if not raw.endswith("%"):
            raise TableError(
                f'shade must be "off" or a percentage from 0% to 100%, not {raw!r}'
            )
        try:
            percentage = Decimal(raw[:-1])
        except InvalidOperation as error:
            raise TableError(
                f'shade must be "off" or a percentage from 0% to 100%, not {raw!r}'
            ) from error
        if not percentage.is_finite() or not 0 <= percentage <= 100:
            raise TableError(
                f'shade must be "off" or a percentage from 0% to 100%, not {raw!r}'
            )
        value = f"{percentage.normalize()}%"
        style = cell.get("style", "").strip()
        if style and not style.endswith(";"):
            style += ";"
        cell.set("style", f"{style} {SHADE_PROPERTY}: {value};".strip())
        _add_class(cell, SHADED_CELL_CLASS)


def _apply_cell_vertical_alignment(table: etree.Element) -> None:
    """Normalize a cell's ``valign`` convention into a stable CSS class.

    The authored attribute reaches us through ``attr_list``, but it is not
    retained as legacy HTML. Both output paths instead implement the same
    Prodockit classes, with unmarked cells top-aligned by their shared CSS.
    """
    for cell in table.iter():
        if cell.tag not in {"th", "td"} or "valign" not in cell.attrib:
            continue
        raw = cell.attrib.pop("valign").strip().lower()
        css_class = VALIGN_CLASSES.get(raw)
        if css_class is None:
            raise TableError(
                'valign must be one of "top", "middle" or "bottom", '
                f"not {raw!r}"
            )
        _add_class(cell, css_class)


def _apply_compact(table: etree.Element, headers: list[etree.Element]) -> None:
    """Moves ``{: .compact }`` from a header cell onto the table.

    Written on a cell because that is where `attr_list` can reach in a
    Markdown table - there is no syntax for attaching a class to the
    table itself - and read from any cell rather than only the first, so
    an author who marks the column they were looking at gets what they
    meant.

    The marker is removed from the cell: it describes the table, and
    leaving it behind would style one cell as well.
    """
    marked = [th for th in headers if COMPACT_MARKER in (th.get("class") or "").split()]
    if not marked:
        return
    for th in marked:
        rest = [c for c in (th.get("class") or "").split() if c != COMPACT_MARKER]
        if rest:
            th.set("class", " ".join(rest))
        else:
            del th.attrib["class"]
    _add_class(table, COMPACT_TABLE_CLASS)


class TablesExtension(Extension):
    """Adds table layout features and rejects failed pipe-table parses."""

    check_source_attributes = True

    def extendMarkdown(self, md: Markdown) -> None:
        md.registerExtension(self)
        if "table" not in md.parser.blockprocessors:
            TableExtension().extendMarkdown(md)
        if self.check_source_attributes:
            md.preprocessors.register(
                MalformedTableAttributePreprocessor(md),
                "prodockit-malformed-table-attributes",
                29,
            )
        md.treeprocessors.register(
            TableWidthTreeprocessor(md),
            "prodockit-tables",
            3,
        )
        md.treeprocessors.register(
            MalformedTableTreeprocessor(md),
            "prodockit-malformed-tables",
            2,
        )


class PreparedTablesExtension(TablesExtension):
    """Format tables after portable preparation has checked source attributes."""

    check_source_attributes = False


def makeExtension(**kwargs: object) -> TablesExtension:
    return TablesExtension(**kwargs)
