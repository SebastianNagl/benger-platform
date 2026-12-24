"""Word documents to the Markdown the editors and graders read.

mammoth converts the Word file to HTML (its own Markdown writer knows only
paragraphs, bold, italic, links, images, lists and headings), and this module
writes that HTML as Markdown:

- Tables become GFM tables; merged cells are split into empty cells.
- Footnotes and endnotes become GFM footnotes (``Text[^1]`` and ``[^1]: …``).
- Underline and superscript stay as ``<u>`` and ``<sup>``, the inline HTML
  the Lösung editor and the Markdown views understand; strikethrough becomes
  ``~~…~~``.
- Bold and italic are written with ``*`` (``**fett**``, ``*kursiv*``), which
  CommonMark also parses inside a word, and whitespace or punctuation at the
  edge of a mark moves out of it where the mark would not parse otherwise.
- Word lists keep their nesting. :func:`services.docx_numbering
  .materialize_numbering` writes each list paragraph's Word label into a run
  with a level style; here consecutive list paragraphs are nested by that
  level. Bullets become ``-`` items; a numbered level whose labels are plain
  ``1.``, ``2.``, … becomes a Markdown ordered list (rendered with the same
  numbers). Any other label (``I.``, ``a)``, ``1.1``) cannot be a Markdown list
  marker, so those items stay paragraphs that start with the Word label, as
  before, and keep their nesting only inside an enclosing list item.

What Markdown cannot hold is simplified and reported in ``flattened`` (codes
from :data:`FLATTENED_MESSAGES`), so the upload can tell the student which
parts to check: list nesting shown without indentation, merged table cells,
several paragraphs or a list in one table cell, a table inside a table,
subscript, and headings deeper than level six. Headings come from
:func:`services.docx_numbering.materialize_numbering`, which marks every
paragraph Word shows as a heading with its level.

Text is escaped only where it could start Markdown syntax: ``\\ * _ ` [ ] ~``
everywhere (and ``|`` in table cells), ``#``, ``-``, ``+``, ``>``, ``=`` and a
number's ``.`` or ``)`` at the start of a line, and ``<`` or ``&`` where they
could open an HTML tag or an entity reference, so ``<<bonjour>>`` stays text.
"""

import re
import unicodedata
from html.parser import HTMLParser

# Run style ids that materialize_numbering gives a list paragraph's label run:
# ``ExtractListN<level>`` for a numbered level, ``ExtractListB<level>`` for a
# bullet. Word has list levels 0-8.
LIST_LEVELS = range(9)


def list_label_style_id(bullet: bool, level: int) -> str:
    return f"ExtractList{'B' if bullet else 'N'}{level}"


def heading_style_id(level: int) -> str:
    """The paragraph style id materialize_numbering gives a heading of Word
    outline level ``level`` (1-9)."""
    return f"ExtractHeading{level}"


_LIST_CLASS_RE = re.compile(r"^extract-list-([nb])-(\d)$")
# Word headings of levels 7-9, deeper than Markdown's six.
_DEEP_HEADING_CLASS = "extract-heading-deep"

# mammoth's style map on top of its defaults: underline (ignored by default),
# the label runs of list paragraphs, as spans this module recognises, and
# the headings materialize_numbering marked.
STYLE_MAP = "\n".join(
    ["u => u"]
    + [
        f"r.{list_label_style_id(kind == 'b', level)} => "
        f"span.extract-list-{kind}-{level}:fresh"
        for kind in "nb"
        for level in LIST_LEVELS
    ]
    + [
        f"p.{heading_style_id(level)} => "
        + (f"h{level}:fresh" if level <= 6 else f"p.{_DEEP_HEADING_CLASS}:fresh")
        for level in range(1, 10)
    ]
)

# German, informal: shown to the student under the upload.
FLATTENED_MESSAGES = {
    "nested_list": (
        "Verschachtelte Aufzählungen stehen ohne Einrückung untereinander; "
        "ihre Nummerierung steht als Text am Anfang der Absätze."
    ),
    "merged_cells": "Verbundene Tabellenzellen wurden in einzelne Zellen aufgeteilt.",
    "cell_paragraphs": (
        "Mehrere Absätze oder Aufzählungen in einer Tabellenzelle stehen jetzt "
        "in einer Zeile."
    ),
    "nested_table": "Eine Tabelle innerhalb einer Tabelle wurde als Text übernommen.",
    "subscript": "Tiefgestellter Text wurde als normaler Text übernommen.",
    "deep_heading": (
        "Überschriften unterhalb der sechsten Ebene stehen als normale Absätze."
    ),
    "inline_marks": (
        "Einige Hervorhebungen (fett, kursiv, durchgestrichen, unterstrichen, "
        "hochgestellt oder Links) ließen sich nicht übernehmen."
    ),
}

# Tie order of marks that open together: links and tags outside, so a
# delimiter touches the text it marks rather than ``>`` or ``)``.
_MARK_ORDER = {"link": 0, "u": 1, "sup": 2, "strong": 3, "em": 4, "s": 5}
# Marks written with delimiter runs, which parse only when they flank text.
_DELIMITED = ("strong", "em", "s")
# Which of them goes first where Markdown cannot write them all.
_DROP_ORDER = ("s", "em", "strong")
_OPEN = {"strong": "**", "em": "*", "s": "~~", "u": "<u>", "sup": "<sup>"}
_CLOSE = {"strong": "**", "em": "*", "s": "~~", "u": "</u>", "sup": "</sup>"}
_TAG_MARKS = {
    "strong": "strong",
    "b": "strong",
    "em": "em",
    "i": "em",
    "s": "s",
    "del": "s",
    "strike": "s",
    "u": "u",
    "sup": "sup",
}
_HEADINGS = {"h1": 1, "h2": 2, "h3": 3, "h4": 4, "h5": 5, "h6": 6}
_VOID = {"br", "img", "hr"}
_NOTE_RE = re.compile(r"^#((?:foot|end)note-[^-]+)$")
_NOTE_ID_RE = re.compile(r"^(?:foot|end)note-")
_ORDERED_LABEL_RE = re.compile(r"^(0|[1-9]\d{0,8})\.$")
_ALWAYS_ESCAPED = set("\\*_`[]~")
_LINE_START_ESCAPED = set("#-+>=")
_TAG_START_RE = re.compile(r"[A-Za-z/!?]")
_ENTITY_RE = re.compile(r"#?[A-Za-z0-9]*(?:;|$)")
_TABS_RE = re.compile(r"[ \t]*\t[ \t]*")


class _Node:
    __slots__ = ("tag", "attrs", "children")

    def __init__(self, tag, attrs):
        self.tag = tag
        self.attrs = attrs
        self.children = []


class _TreeBuilder(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("root", {})
        self._stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, dict(attrs))
        self._stack[-1].children.append(node)
        if tag not in _VOID:
            self._stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self._stack[-1].children.append(_Node(tag, dict(attrs)))

    def handle_endtag(self, tag):
        for index in range(len(self._stack) - 1, 0, -1):
            if self._stack[index].tag == tag:
                del self._stack[index:]
                return

    def handle_data(self, data):
        if data:
            self._stack[-1].children.append(data)


class _Item:
    """One Word list paragraph: its level, kind, label, content, sub-items."""

    __slots__ = ("bullet", "level", "label", "content", "children")

    def __init__(self, bullet, level, label, content):
        self.bullet = bullet
        self.level = level
        self.label = label
        self.content = content
        self.children = []


def _text_of(node) -> str:
    if isinstance(node, str):
        return node
    return "".join(_text_of(child) for child in node.children)


def _is_punct(ch) -> bool:
    return ch is not None and unicodedata.category(ch)[0] in "PS"


def _is_space(ch) -> bool:
    return ch is None or ch.isspace()


def _indent(markdown: str, width: int) -> str:
    pad = " " * width
    return "\n".join(pad + line if line else line for line in markdown.split("\n"))


class _Converter:
    def __init__(self):
        self.flattened: list[str] = []
        self._note_labels: dict[str, str] = {}
        self._in_cell = 0

    def flag(self, code: str) -> None:
        if code not in self.flattened:
            self.flattened.append(code)

    # -- blocks ------------------------------------------------------------

    def blocks(self, children) -> list[tuple[str, bool]]:
        """Markdown blocks of ``children``: ``(markdown, tight)`` pairs, where
        ``tight`` marks a list that may follow a list item's first line
        without a blank line."""
        out: list[tuple[str, bool]] = []
        items: list[_Item] = []

        def flush():
            if items:
                out.extend(self._list_blocks(_nest(items)))
                items.clear()

        for node in children:
            if isinstance(node, str):
                if node.strip():
                    flush()
                    out.append((self._inline([node]), False))
                continue
            tag = node.tag
            if tag == "p":
                if node.attrs.get("class") == _DEEP_HEADING_CLASS:
                    self.flag("deep_heading")
                item = _list_item(node)
                if item is not None:
                    items.append(item)
                    continue
                flush()
                text = self._inline(node.children)
                if text:
                    out.append((text, False))
            elif tag in _HEADINGS:
                flush()
                text = self._inline(node.children, breaks=" ", line_start=False)
                if text:
                    if self._in_cell:
                        out.append((text, False))
                    else:
                        if text.endswith("#"):
                            text = text[:-1] + "\\#"
                        out.append(("#" * _HEADINGS[tag] + " " + text, False))
            elif tag in ("ul", "ol"):
                flush()
                if _is_notes_list(node):
                    out.extend(self._note_definitions(node))
                else:
                    out.extend(self._list_blocks(self._html_list_items(node)))
            elif tag == "table":
                flush()
                if self._in_cell:
                    self.flag("nested_table")
                    text = self._inline([_table_text(node)])
                    if text:
                        out.append((text, False))
                else:
                    table = self._table(node)
                    if table:
                        out.append((table, False))
            elif tag in ("hr",):
                continue
            elif tag in (
                "img",
                "br",
                "a",
                "span",
                "strong",
                "em",
                "u",
                "s",
                "sup",
                "sub",
            ):
                # Inline content at block level: its own paragraph.
                flush()
                text = self._inline([node])
                if text:
                    out.append((text, False))
            else:
                flush()
                out.extend(self.blocks(node.children))
        flush()
        return out

    def _list_blocks(self, siblings: list[_Item]) -> list[tuple[str, bool]]:
        out: list[tuple[str, bool]] = []
        index = 0
        while index < len(siblings):
            end = index + 1
            while (
                end < len(siblings) and siblings[end].bullet == siblings[index].bullet
            ):
                end += 1
            run = siblings[index:end]
            index = end
            if run[0].bullet:
                out.append(self._markdown_list(run, None))
                continue
            numbers = [_ORDERED_LABEL_RE.match(item.label) for item in run]
            if all(numbers) and all(
                int(m.group(1)) == int(numbers[0].group(1)) + offset
                for offset, m in enumerate(numbers)
            ):
                out.append(self._markdown_list(run, int(numbers[0].group(1))))
                continue
            for item in run:
                text = self._inline(item.content, prefix=item.label)
                if text:
                    out.append((text, False))
                if item.children:
                    if not self._in_cell:
                        self.flag("nested_list")
                    out.extend(self._list_blocks(item.children))
        return out

    def _markdown_list(self, run: list[_Item], start) -> tuple[str, bool]:
        rendered = []
        loose = False
        for offset, item in enumerate(run):
            marker = "- " if start is None else f"{start + offset}. "
            head = self._inline(item.content)
            text = (
                marker + _indent(head, len(marker)).lstrip(" ")
                if head
                else marker.rstrip()
            )
            for child, tight in self._list_blocks(item.children):
                if not tight:
                    loose = True
                text += ("\n" if tight else "\n\n") + _indent(child, len(marker))
            rendered.append(text)
        markdown = ("\n\n" if loose else "\n").join(rendered)
        return markdown, not loose and (start is None or start == 1)

    def _html_list_items(self, node) -> list[_Item]:
        """Items of a list mammoth wrote itself (list paragraphs come with
        labels; this only covers lists the numbering pass did not see)."""
        bullet = node.tag == "ul"
        try:
            number = int(node.attrs.get("start") or 1)
        except ValueError:
            number = 1
        items = []
        for child in node.children:
            if isinstance(child, str) or child.tag != "li":
                continue
            content, sub = [], []
            for part in child.children:
                if not isinstance(part, str) and part.tag in ("ul", "ol"):
                    sub.extend(self._html_list_items(part))
                elif not isinstance(part, str) and part.tag == "p":
                    content.extend(
                        part.children if not content else [" ", *part.children]
                    )
                else:
                    content.append(part)
            item = _Item(bullet, 0, "" if bullet else f"{number}.", content)
            item.children = sub
            items.append(item)
            number += 1
        return items

    def _note_definitions(self, node) -> list[tuple[str, bool]]:
        out = []
        for li in node.children:
            if isinstance(li, str) or li.tag != "li":
                continue
            note_id = li.attrs.get("id", "")
            label = self._note_labels.get(note_id) or note_id
            parts = [text for text, _tight in self.blocks(li.children)]
            if not parts:
                continue
            definition = f"[^{label}]: " + _indent(parts[0], 4).lstrip(" ")
            for part in parts[1:]:
                definition += "\n\n" + _indent(part, 4)
            out.append((definition, False))
        return out

    def _table(self, node) -> str:
        rows = []
        for row in _table_rows(node):
            rows.append(
                [
                    cell
                    for cell in row.children
                    if not isinstance(cell, str) and cell.tag in ("td", "th")
                ]
            )
        grid: list[list[str]] = []
        carried: dict[int, int] = {}
        for cells in rows:
            line: list[str] = []
            queue = list(cells)
            column = 0
            # A cell merged from above takes its column first; a row with
            # fewer cells than the merged ones beside it is filled up.
            while queue or any(col >= column for col in carried):
                if carried.get(column):
                    line.append("")
                    carried[column] -= 1
                    if not carried[column]:
                        del carried[column]
                    column += 1
                    continue
                if not queue:
                    line.append("")
                    column += 1
                    continue
                cell = queue.pop(0)
                span = _int_attr(cell, "colspan")
                down = _int_attr(cell, "rowspan")
                line.append(self._cell(cell))
                line.extend([""] * (span - 1))
                if span > 1 or down > 1:
                    self.flag("merged_cells")
                if down > 1:
                    for col in range(column, column + span):
                        carried[col] = down - 1
                column += span
            grid.append(line)
        if not grid:
            return ""
        width = max(len(line) for line in grid)
        if width == 0:
            return ""
        lines = []
        for index, line in enumerate(grid):
            line = line + [""] * (width - len(line))
            lines.append("| " + " | ".join(line) + " |")
            if index == 0:
                lines.append("|" + " --- |" * width)
        return "\n".join(lines)

    def _cell(self, cell) -> str:
        self._in_cell += 1
        try:
            parts = [text for text, _tight in self.blocks(cell.children)]
        finally:
            self._in_cell -= 1
        if len(parts) > 1 or any("\n" in part for part in parts):
            self.flag("cell_paragraphs")
        return " ".join(" ".join(part.split("\n")) for part in parts).strip()

    # -- inline ------------------------------------------------------------

    def _inline(
        self, nodes, prefix: str = "", breaks: str | None = None, line_start=True
    ) -> str:
        elements: list[list] = []
        for ch in prefix:
            elements.append(["c", ch, set()])
        if prefix and nodes:
            elements.append(["c", " ", set()])
        self._collect(nodes, (), elements)
        if self._in_cell:
            breaks, line_start = " ", False
        text, lost = _serialize(
            elements, breaks=breaks, line_start=line_start, cell=bool(self._in_cell)
        )
        if lost:
            self.flag("inline_marks")
        return text

    def _collect(self, nodes, marks: tuple, out: list) -> None:
        for node in nodes:
            if isinstance(node, str):
                for ch in _TABS_RE.sub(" ", node).replace("\n", " "):
                    out.append(["c", ch, set(marks)])
                continue
            tag = node.tag
            if tag == "br":
                out.append(["br", "\n", set()])
            elif tag == "img":
                src = node.attrs.get("src") or ""
                if src:
                    alt = _escape_plain(node.attrs.get("alt") or "")
                    out.append(["a", f"![{alt}]({_link_target(src)})", set(marks)])
            elif tag == "a":
                href = node.attrs.get("href") or ""
                note = _NOTE_RE.match(href)
                if note and "-ref-" not in href:
                    label = _text_of(node).strip().strip("[]") or note.group(1)
                    label = re.sub(r"[^\w-]", "", label) or note.group(1)
                    self._note_labels[note.group(1)] = label
                    out.append(["a", f"[^{label}]", set(marks)])
                elif href.startswith("#"):
                    # The back link of a note, or a link inside the document
                    # (a table of contents entry): the text stays, unlinked.
                    if not _NOTE_ID_RE.match(href[1:]):
                        self._collect(node.children, marks, out)
                elif href:
                    self._collect(node.children, marks + (("link", href),), out)
                else:
                    self._collect(node.children, marks, out)
            elif tag == "sup" and _only_note_reference(node):
                self._collect(node.children, marks, out)
            elif tag == "sub":
                if _text_of(node).strip():
                    self.flag("subscript")
                self._collect(node.children, marks, out)
            elif tag in _TAG_MARKS:
                self._collect(node.children, marks + (_TAG_MARKS[tag],), out)
            else:
                self._collect(node.children, marks, out)


def _nest(items: list[_Item]) -> list[_Item]:
    roots: list[_Item] = []
    stack: list[_Item] = []
    for item in items:
        while stack and stack[-1].level >= item.level:
            stack.pop()
        (stack[-1].children if stack else roots).append(item)
        stack.append(item)
    return roots


def _list_item(paragraph) -> _Item | None:
    """The list item of a paragraph whose label run materialize_numbering
    marked, or None for an ordinary paragraph."""
    for index, child in enumerate(paragraph.children):
        if isinstance(child, str):
            if child.strip():
                return None
            continue
        if (
            child.tag == "a"
            and not child.attrs.get("href")
            and not _text_of(child).strip()
        ):
            continue
        match = (
            _LIST_CLASS_RE.match(child.attrs.get("class", ""))
            if child.tag == "span"
            else None
        )
        if not match:
            return None
        rest = paragraph.children[:index] + paragraph.children[index + 1 :]
        return _Item(
            match.group(1) == "b",
            int(match.group(2)),
            " ".join(_text_of(child).split()),
            _strip_leading_space(rest),
        )
    return None


def _strip_leading_space(nodes: list) -> list:
    nodes = list(nodes)
    while nodes and isinstance(nodes[0], str):
        stripped = nodes[0].lstrip()
        if stripped:
            nodes[0] = stripped
            break
        nodes.pop(0)
    return nodes


def _is_notes_list(node) -> bool:
    items = [c for c in node.children if not isinstance(c, str) and c.tag == "li"]
    return bool(items) and all(
        _NOTE_ID_RE.match(li.attrs.get("id", "")) for li in items
    )


def _only_note_reference(node) -> bool:
    children = [c for c in node.children if not (isinstance(c, str) and not c.strip())]
    return (
        len(children) == 1
        and not isinstance(children[0], str)
        and children[0].tag == "a"
        and bool(_NOTE_RE.match(children[0].attrs.get("href") or ""))
    )


def _table_rows(node):
    for child in node.children:
        if isinstance(child, str):
            continue
        if child.tag == "tr":
            yield child
        elif child.tag in ("thead", "tbody", "tfoot"):
            yield from _table_rows(child)


def _table_text(node) -> str:
    """The text of a table, cell by cell, on one line."""
    cells = []

    def visit(element):
        for child in element.children:
            if isinstance(child, str):
                continue
            if child.tag in ("td", "th"):
                cells.append(" ".join(_text_of(child).split()))
            else:
                visit(child)

    visit(node)
    return " ".join(cell for cell in cells if cell)


def _int_attr(node, name) -> int:
    try:
        return max(1, min(int(node.attrs.get(name) or 1), 1000))
    except ValueError:
        return 1


def _link_target(href: str) -> str:
    return (
        href.replace(" ", "%20")
        .replace("<", "%3C")
        .replace(">", "%3E")
        .replace("|", "%7C")
        .replace("(", "\\(")
        .replace(")", "\\)")
    )


def _escape_plain(text: str) -> str:
    """Escape image alt text, which may also stand in a table cell."""
    return "".join("\\" + ch if ch in "\\[]|" else ch for ch in text)


# -- delimiter fitting and serialization ----------------------------------------


def _edge(element, last: bool):
    """The character a delimiter next to ``element`` sees."""
    if element is None:
        return None
    if element[0] == "a":
        return element[1][-1] if last else element[1][0]
    return element[1]


def _is_word(ch) -> bool:
    return not _is_space(ch) and not _is_punct(ch)


def _leave_edge_tags(
    elements: list, position: int, start: int, stop: int, lost: list
) -> None:
    """The space or punctuation at ``position`` just left a delimited mark
    whose run is now ``start``-``stop``: take it out of a tag or link that
    starts (or ends) there too and would otherwise cross that run, so the
    two keep nesting. Taking it from visible text is noted in ``lost``."""
    element = elements[position]
    for mark in [m for m in element[2] if m not in _DELIMITED]:
        if position < start:
            tag_end = _span(elements, mark, position, forward=True).stop
            crosses = position == 0 or mark not in elements[position - 1][2]
            crosses = crosses and start < tag_end < stop
        else:
            tag_start = _span(elements, mark, position, forward=False).start
            crosses = position + 1 == len(elements) or (
                mark not in elements[position + 1][2]
            )
            crosses = crosses and start < tag_start < stop
        if crosses:
            element[2].discard(mark)
            if not _is_space(_edge(element, last=False)):
                lost.append(mark)


def _fit_delimiters(elements: list, lost: list) -> None:
    """Move whitespace and punctuation at the edges of bold, italic and
    strikethrough out of the mark where CommonMark would not parse it.

    A ``*`` run opens only before a non-space character, and before
    punctuation only when whitespace or punctuation precedes it (likewise
    for closing). So ``Wort(**x**)`` parses while ``Wort**(x)**`` would not.
    """
    for _round in range(len(elements) + 1):
        changed = False
        for mark in _DELIMITED:
            index = 0
            while index < len(elements):
                if mark not in elements[index][2]:
                    index += 1
                    continue
                end = index
                while end < len(elements) and mark in elements[end][2]:
                    end += 1
                start, stop = index, end
                while start < stop:
                    first = elements[start]
                    before = elements[start - 1] if start else None
                    ch = _edge(first, last=False)
                    if (
                        first[0] == "br"
                        or _is_space(ch)
                        or (_is_punct(ch) and _is_word(_edge(before, last=True)))
                    ):
                        first[2].discard(mark)
                        start += 1
                        _leave_edge_tags(elements, start - 1, start, stop, lost)
                        changed = True
                    else:
                        break
                while stop > start:
                    last = elements[stop - 1]
                    after = elements[stop] if stop < len(elements) else None
                    ch = _edge(last, last=True)
                    if (
                        last[0] == "br"
                        or _is_space(ch)
                        or (_is_punct(ch) and _is_word(_edge(after, last=False)))
                    ):
                        last[2].discard(mark)
                        stop -= 1
                        _leave_edge_tags(elements, stop, start, stop, lost)
                        changed = True
                    else:
                        break
                index = end
        if not changed:
            return


def _opening_order(elements: list, index: int, marks) -> list:
    """Marks that open together at ``index``: the one whose run lasts
    longest outermost, so it is not closed and reopened where a shorter one
    ends (ties in :data:`_MARK_ORDER`)."""

    def run_length(mark):
        end = index
        while end < len(elements) and mark in elements[end][2]:
            end += 1
        return end - index

    return sorted(
        marks,
        key=lambda m: (
            -run_length(m),
            _MARK_ORDER[m[0] if isinstance(m, tuple) else m],
        ),
    )


def _plan(elements: list, breaks) -> list:
    """How the marks open and close at each element: ``(depth, closed,
    opened)`` (keep the open marks up to ``depth``, close ``closed``, open
    ``opened``), or None for a space skipped at the start of a line."""
    steps: list = []
    stack: list = []
    at_start = True
    for index, (kind, value, marks) in enumerate(elements):
        if kind == "br":
            steps.append((0, stack[::-1], []))
            stack = []
            at_start = breaks is None
            continue
        if at_start and kind == "c" and value.isspace():
            steps.append(None)
            continue
        depth = 0
        while depth < len(stack) and stack[depth] in marks:
            depth += 1
        closed = stack[depth:][::-1]
        opened = _opening_order(elements, index, marks.difference(stack[:depth]))
        stack = stack[:depth] + opened
        steps.append((depth, closed, opened))
        at_start = False
    return steps


def _drop(elements: list, mark, span: range) -> bool:
    """Remove ``mark`` from the elements in ``span``; whether that took it
    from visible text."""
    visible = False
    for position in span:
        elements[position][2].discard(mark)
        visible = visible or not _is_space(_edge(elements[position], last=False))
    return visible


def _fit_splits(elements: list, steps: list, lost: list) -> bool:
    """Where crossing marks close a delimited mark only to reopen it, move
    whitespace and punctuation out of it as :func:`_fit_delimiters` does at
    the edges of a run. Where nothing can move (inside a word), the closing
    and the reopening delimiters would touch and read as one run, so the
    mark is dropped from the shorter side of the split instead (noted in
    ``lost``). Returns whether anything changed."""
    changed = False
    previous = None
    for index, step in enumerate(steps):
        if step is None:
            continue
        _depth, closed, opened = step
        for mark in set(closed).intersection(opened).intersection(_DELIMITED):
            changed = True
            first, last = elements[index], elements[previous]
            moved = False
            ch = _edge(first, last=False)
            if _is_space(ch) or (_is_punct(ch) and _is_word(_edge(last, last=True))):
                first[2].discard(mark)
                moved = True
            ch = _edge(last, last=True)
            if _is_space(ch) or (_is_punct(ch) and _is_word(_edge(first, last=False))):
                last[2].discard(mark)
                moved = True
            if moved:
                continue
            before = _span(elements, mark, previous, forward=False)
            after = _span(elements, mark, index, forward=True)
            if _drop(elements, mark, before if len(before) <= len(after) else after):
                lost.append(mark)
        previous = index
    return changed


def _span(elements: list, mark, index: int, forward: bool) -> range:
    """The elements of the run of ``mark`` from ``index`` on (or up to it)."""
    if forward:
        end = index
        while end < len(elements) and mark in elements[end][2]:
            end += 1
        return range(index, end)
    start = index
    while start > 0 and mark in elements[start - 1][2]:
        start -= 1
    return range(start, index + 1)


def _token(mark, opening: bool) -> str:
    if isinstance(mark, tuple):
        return "[" if opening else f"]({_link_target(mark[1])})"
    return _OPEN[mark] if opening else _CLOSE[mark]


def _fit_boundaries(elements: list, steps: list, lost: list) -> bool:
    """Where delimiters that close or open together stand next to another
    delimiter, a link bracket or a tag instead of text (``a**~~b``), check
    each delimiter run against the characters it really touches; a run
    that CommonMark could not read as a delimiter makes its side lose a
    mark (strikethrough first, then italic, then bold). So does a run inside
    a word that only opens while the other mark written with ``*`` is open,
    when CommonMark's rule of 3 lets it close that mark instead. Dropped
    marks are noted in ``lost``; boundaries a drop reaches wait for the
    next plan. Returns whether anything changed."""
    changed = False
    settled = -1
    previous = None
    stack: list = []
    run_length: dict = {}
    for index, step in enumerate(steps):
        if step is None:
            continue
        depth, closed, opened = step
        for m in closed:
            run_length.pop(m, None)
        stack = stack[:depth]
        kept = [m for m in stack if m in _DELIMITED]
        stack += opened
        tokens = [(mark, False) for mark in closed] + [(mark, True) for mark in opened]
        left = _edge(elements[previous], last=True) if previous is not None else None
        right = (
            None if elements[index][0] == "br" else _edge(elements[index], last=False)
        )
        position = 0 if index > settled else len(tokens)
        while position < len(tokens):
            mark = tokens[position][0]
            if mark not in _DELIMITED:
                position += 1
                continue
            char = _OPEN[mark][0]
            end = position
            while (
                end < len(tokens)
                and tokens[end][0] in _DELIMITED
                and _OPEN[tokens[end][0]][0] == char
            ):
                end += 1
            before = _token(*tokens[position - 1])[-1] if position else left
            after = _token(*tokens[end])[0] if end < len(tokens) else right
            group = tokens[position:end]
            length = sum(len(_OPEN[m]) for m, _opening in group)
            can_open = not _is_space(after) and (
                not _is_punct(after) or _is_space(before) or _is_punct(before)
            )
            can_close = not _is_space(before) and (
                not _is_punct(before) or _is_space(after) or _is_punct(after)
            )
            opens = any(opening for _m, opening in group)
            closes = not all(opening for _m, opening in group)
            ambiguous = (
                opens
                and not closes
                and can_close
                and any(
                    _OPEN[m][0] == char
                    and m in run_length
                    and (run_length[m] + length) % 3
                    for m in kept
                )
            )
            if opens and (not can_open or ambiguous):
                drop = next(m for m in _DROP_ORDER if m in opened)
                span = _span(elements, drop, index, forward=True)
            elif closes and not can_close:
                drop = next(m for m in _DROP_ORDER if m in closed)
                span = _span(elements, drop, previous, forward=False)
            else:
                span = None
            if span is not None:
                if _drop(elements, drop, span):
                    lost.append(drop)
                changed = True
                settled = max(index, span.stop)
                break
            for m, opening in group:
                if opening:
                    run_length[m] = length
            position = end
        previous = index
    return changed


def _serialize(
    elements: list, breaks, line_start: bool, cell: bool
) -> tuple[str, bool]:
    """The Markdown of ``elements``, and whether bold, italic,
    strikethrough, a tag or a link had to be dropped from some text."""
    out: list[str] = []

    def close(marks):
        for mark in marks:
            if isinstance(mark, tuple):
                out.append(f"]({_link_target(mark[1])})")
            else:
                out.append(_CLOSE[mark])

    # Breaks at the edges of a paragraph mean nothing in Markdown.
    while elements and elements[0][0] == "br":
        elements = elements[1:]
    while elements and elements[-1][0] == "br":
        elements = elements[:-1]
    lost: list = []
    _fit_delimiters(elements, lost)
    steps = _plan(elements, breaks)
    while _fit_splits(elements, steps, lost) or _fit_boundaries(elements, steps, lost):
        _fit_delimiters(elements, lost)
        steps = _plan(elements, breaks)
    open_marks: list = []
    at_start = True
    escape_at: set[int] = set()
    count = len(elements)
    for index, (kind, value, marks) in enumerate(elements):
        step = steps[index]
        if step is None:
            continue
        depth, closed, opened = step
        close(closed)
        open_marks = open_marks[:depth] + opened
        if kind == "br":
            while out and out[-1].isspace():
                out.pop()
            # A hard break is a backslash at the end of the line.
            out.append("\\\n" if breaks is None else breaks)
            at_start = breaks is None
            continue
        for mark in opened:
            out.append("[" if isinstance(mark, tuple) else _OPEN[mark])
        if kind == "a":
            out.append(value)
            at_start = False
            continue
        ch = value
        if at_start and line_start:
            if ch in _LINE_START_ESCAPED:
                escape_at.add(index)
            elif ch.isdigit():
                end = index
                while (
                    end < count
                    and elements[end][0] == "c"
                    and elements[end][1].isdigit()
                ):
                    end += 1
                if end < count and elements[end][0] == "c" and elements[end][1] in ".)":
                    escape_at.add(end)
        at_start = False
        if ch in _ALWAYS_ESCAPED or (cell and ch == "|") or index in escape_at:
            out.append("\\" + ch)
        elif ch == "<":
            following = _plain_after(elements, index, 1)
            out.append(
                "&lt;" if not following or _TAG_START_RE.match(following) else "<"
            )
        elif ch == "&":
            following = _plain_after(elements, index, 64)
            out.append("&amp;" if _ENTITY_RE.match(following) else "&")
        elif ch == " " and out and out[-1].endswith(" "):
            # Markdown shows one space either way.
            continue
        else:
            out.append(ch)
    close(open_marks[::-1])
    return "".join(out).strip(), bool(lost)


def _plain_after(elements, index, limit) -> str:
    """Up to ``limit`` characters after ``index`` that carry the same marks
    (a mark boundary or the end counts as the end of the text)."""
    marks = elements[index][2]
    chars = []
    for kind, value, other in elements[index + 1 : index + 1 + limit]:
        if kind != "c" or other != marks:
            break
        chars.append(value)
    return "".join(chars)


def html_to_markdown(html: str) -> tuple[str, list[str]]:
    """Markdown of mammoth's HTML, and the codes of what was flattened."""
    builder = _TreeBuilder()
    builder.feed(html)
    builder.close()
    converter = _Converter()
    blocks = converter.blocks(builder.root.children)
    markdown = "\n\n".join(text for text, _tight in blocks if text)
    return re.sub(r"\n{3,}", "\n\n", markdown).strip(), converter.flattened
