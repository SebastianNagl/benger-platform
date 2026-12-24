"""Materialize Word list labels before Mammoth discards their definitions.

Every list paragraph (numbered or bullet) leaves its Word list and starts with
a run holding its Word label, styled with its kind and level
(:func:`services.docx_markdown.list_label_style_id`). The Markdown writer
nests the items by that level and decides whether a label can be a Markdown
list marker; otherwise it stays text, so editors cannot renumber it. The rest
of the document is still converted by Mammoth, including inline styles.

Every paragraph Word shows as a heading (a heading style, a style based on
one, or an outline level) gets the paragraph style
:func:`services.docx_markdown.heading_style_id` of its level, which the style
map turns into a Markdown heading, so mammoth's defaults (which know only the
built-in heading style names) do not leave the others as plain paragraphs.
"""

import io
import re
import zipfile
from xml.etree import ElementTree as ET

from services.docx_markdown import heading_style_id, list_label_style_id

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_PARTS = ("word/document.xml", "word/footnotes.xml", "word/endnotes.xml")
_HEADING_NAME_RE = re.compile(r"^heading ([1-9])$", re.IGNORECASE)
_HEADING_ID_RE = re.compile(r"^Heading([1-9])$")


def _val(element, path, default=None):
    node = element.find(path) if element is not None else None
    return node.get(W + "val", default) if node is not None else default


def _format(value, fmt):
    if fmt in {"upperLetter", "lowerLetter"} and value > 0:
        # Word repeats the letter after Z: AA, BB, ..., ZZ, AAA.
        repeat, digit = divmod(value - 1, 26)
        result = chr(65 + digit) * (repeat + 1)
        return result.lower() if fmt == "lowerLetter" else result
    if fmt in {"upperRoman", "lowerRoman"} and 0 < value < 4000:
        result = ""
        for number, letters in (
            (1000, "M"),
            (900, "CM"),
            (500, "D"),
            (400, "CD"),
            (100, "C"),
            (90, "XC"),
            (50, "L"),
            (40, "XL"),
            (10, "X"),
            (9, "IX"),
            (5, "V"),
            (4, "IV"),
            (1, "I"),
        ):
            count, value = divmod(value, number)
            result += letters * count
        return result.lower() if fmt == "lowerRoman" else result
    if fmt == "decimalZero":
        return str(value).zfill(2)
    if fmt == "none":
        return ""
    return str(value)


def materialize_numbering(data: bytes) -> bytes:
    """Resolve numbering instances, style inheritance, overrides and restarts,
    and give headings the style of their level."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        numbering = (
            ET.fromstring(archive.read("word/numbering.xml"))
            if "word/numbering.xml" in archive.namelist()
            else ET.Element(W + "numbering")
        )
        # Footnotes and endnotes are separate stories with their own lists.
        parts = {
            name: ET.fromstring(archive.read(name))
            for name in _PARTS
            if name in archive.namelist()
        }
        styles = {}
        if "word/styles.xml" in archive.namelist():
            styles = {
                s.get(W + "styleId"): s
                for s in ET.fromstring(archive.read("word/styles.xml"))
            }
        abstracts = {
            a.get(W + "abstractNumId"): a for a in numbering.findall(W + "abstractNum")
        }
        instances = {n.get(W + "numId"): n for n in numbering.findall(W + "num")}

        def properties(style_id, seen=None):
            seen = set() if seen is None else seen
            if style_id in seen or style_id not in styles:
                return {}
            seen.add(style_id)
            style = styles[style_id]
            result = properties(_val(style, W + "basedOn"), seen)
            num = style.find(W + "pPr/" + W + "numPr")
            if num is not None:
                result.update(
                    {
                        key: _val(num, W + key)
                        for key in ("numId", "ilvl")
                        if num.find(W + key) is not None
                    }
                )
            return result

        def levels(num_id, seen=None):
            seen = set() if seen is None else seen
            if num_id in seen or num_id not in instances:
                return {}
            seen.add(num_id)
            instance = instances[num_id]
            abstract = abstracts.get(_val(instance, W + "abstractNumId"))
            if abstract is None:
                return {}
            linked = properties(_val(abstract, W + "numStyleLink")).get("numId")
            result = levels(linked, seen) if linked else {}
            result.update(
                {
                    int(lvl.get(W + "ilvl")): {c.tag: c.get(W + "val") for c in lvl}
                    for lvl in abstract.findall(W + "lvl")
                }
            )
            for override in instance.findall(W + "lvlOverride"):
                index = int(override.get(W + "ilvl"))
                replacement = override.find(W + "lvl")
                if replacement is not None:
                    result[index] = {c.tag: c.get(W + "val") for c in replacement}
                start = _val(override, W + "startOverride")
                if start is not None:
                    result.setdefault(index, {})[W + "start"] = start
            return result

        def heading_level(ppr, style_id):
            """Word's outline level of a paragraph (1-9), or None for body
            text: its own outline level, else that of the nearest style in its
            basedOn chain that is a heading style or sets one."""
            own = _val(ppr, W + "outlineLvl")
            seen = set()
            while own is None and style_id in styles and style_id not in seen:
                seen.add(style_id)
                style = styles[style_id]
                builtin = _HEADING_NAME_RE.match(
                    _val(style, W + "name", "")
                ) or _HEADING_ID_RE.match(style_id)
                if builtin:
                    return int(builtin.group(1))
                own = _val(style, W + "pPr/" + W + "outlineLvl")
                style_id = _val(style, W + "basedOn")
            if own is None or not own.isdigit() or int(own) > 8:
                return None
            return int(own) + 1

        default_style = next(
            (
                key
                for key, style in styles.items()
                if style.get(W + "type") == "paragraph"
                and style.get(W + "default") == "1"
            ),
            None,
        )
        definitions = {num_id: levels(num_id) for num_id in instances}
        # Instances of one abstract definition continue a single sequence
        # unless they override a level, which starts their own sequence.
        sequences = {
            num_id: (
                num_id
                if instance.find(W + "lvlOverride") is not None
                else ("abstract", _val(instance, W + "abstractNumId"))
            )
            for num_id, instance in instances.items()
        }
        for root in parts.values():
            counters = {}
            for paragraph in root.iter(W + "p"):
                ppr = paragraph.find(W + "pPr")
                style_id = _val(ppr, W + "pStyle", default_style)
                level = heading_level(ppr, style_id)
                if level is not None:
                    if ppr is None:
                        ppr = ET.Element(W + "pPr")
                        paragraph.insert(0, ppr)
                    pstyle = ppr.find(W + "pStyle")
                    if pstyle is None:
                        pstyle = ET.Element(W + "pStyle")
                        ppr.insert(0, pstyle)
                    pstyle.set(W + "val", heading_style_id(level))
                props = properties(style_id)
                num = ppr.find(W + "numPr") if ppr is not None else None
                if num is not None:
                    props.update(
                        {
                            key: _val(num, W + key)
                            for key in ("numId", "ilvl")
                            if num.find(W + key) is not None
                        }
                    )
                num_id = props.get("numId")
                index = int(props.get("ilvl", "0"))
                definition = definitions.get(num_id, {})
                # A level linked to a paragraph style determines that style's level,
                # including paragraphs using a style derived from the linked one.
                seen_styles = set()
                while style_id in styles and style_id not in seen_styles:
                    seen_styles.add(style_id)
                    linked_level = next(
                        (
                            level
                            for level, values in definition.items()
                            if values.get(W + "pStyle") == style_id
                        ),
                        None,
                    )
                    if linked_level is not None:
                        index = linked_level
                        break
                    style_id = _val(styles[style_id], W + "basedOn")
                if num_id == "0" or index not in definition:
                    continue
                current = definition[index]
                counts = counters.setdefault(sequences[num_id], {})
                counts[index] = (
                    counts[index] + 1
                    if index in counts
                    else int(current.get(W + "start", "1"))
                )
                # lvlRestart is one-based; omitted means the immediately higher level.
                for deeper in list(counts):
                    restart = int(definition[deeper].get(W + "lvlRestart", str(deeper)))
                    if deeper > index and restart and index < restart:
                        del counts[deeper]

                def substitute(
                    match, definition=definition, counts=counts, current=current
                ):
                    level = int(match.group(1)) - 1
                    referenced = definition.get(level, {})
                    value = counts.get(level, int(referenced.get(W + "start", "1")))
                    fmt = (
                        "decimal"
                        if W + "isLgl" in current
                        and current[W + "isLgl"] not in {"0", "false", "off"}
                        else referenced.get(W + "numFmt", "decimal")
                    )
                    return _format(value, fmt)

                bullet = current.get(W + "numFmt") == "bullet"
                # The bullet character itself does not matter: the item becomes
                # a Markdown bullet. Text keeps the run when mammoth drops empty ones.
                label = (
                    "\u2022"
                    if bullet
                    else re.sub(r"%([1-9])", substitute, current.get(W + "lvlText", ""))
                )
                if ppr is None:
                    ppr = ET.Element(W + "pPr")
                    paragraph.insert(0, ppr)
                if num is not None:
                    ppr.remove(num)
                num = ET.SubElement(ppr, W + "numPr")
                ET.SubElement(num, W + "numId", {W + "val": "0"})
                run = ET.Element(W + "r")
                # The run style tells the Markdown writer that this paragraph
                # is a list item, and of which level (services.docx_markdown).
                ET.SubElement(
                    ET.SubElement(run, W + "rPr"),
                    W + "rStyle",
                    {W + "val": list_label_style_id(bullet, min(index, 8))},
                )
                text = ET.SubElement(
                    run,
                    W + "t",
                    {"{http://www.w3.org/XML/1998/namespace}space": "preserve"},
                )
                text.text = (
                    label + ("" if current.get(W + "suff") == "nothing" else " ")
                ) or " "
                paragraph.insert(list(paragraph).index(ppr) + 1, run)
        output = io.BytesIO()
        with zipfile.ZipFile(output, "w") as rewritten:
            for entry in archive.infolist():
                rewritten.writestr(
                    entry,
                    (
                        ET.tostring(
                            parts[entry.filename],
                            encoding="utf-8",
                            xml_declaration=True,
                        )
                        if entry.filename in parts
                        else archive.read(entry.filename)
                    ),
                )
        return output.getvalue()
