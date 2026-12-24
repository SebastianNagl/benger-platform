"""Word display labels are the oracle, including the reported French outline.

These execute the public extraction interface through real Mammoth; decimal-only
conversion, ignored overrides and Markdown lists that would show other labels
than Word all fail these checks. Plain ``1.``, ``2.`` labels may become a
Markdown ordered list, which renders the same numbers.
"""

import io
from pathlib import Path
from xml.etree import ElementTree as ET
from zipfile import ZipFile

import pytest

from services.text_extraction import extract_text

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
FIXTURE = Path(__file__).parents[1] / "fixtures/documents/french-outline.docx"


def _variant(
    sequence,
    *,
    formats=None,
    level_text=None,
    starts=None,
    restart=None,
    overrides="",
    styles=None,
    linked_style_level=None,
):
    with ZipFile(FIXTURE) as source:
        numbering = ET.fromstring(source.read("word/numbering.xml"))
        abstract = numbering.find(W + "abstractNum")
        for index, level in enumerate(abstract.findall(W + "lvl")):
            if formats and index in formats:
                level.find(W + "numFmt").set(W + "val", formats[index])
            if level_text and index in level_text:
                level.find(W + "lvlText").set(W + "val", level_text[index])
            if starts and index in starts:
                level.find(W + "start").set(W + "val", str(starts[index]))
            if restart and index in restart:
                ET.SubElement(level, W + "lvlRestart", {W + "val": str(restart[index])})
        if linked_style_level is not None:
            level = abstract.findall(W + "lvl")[linked_style_level]
            ET.SubElement(level, W + "pStyle", {W + "val": "Parent"})
        if overrides:
            extra = ET.fromstring(
                f'<w:numbering xmlns:w="{W[1:-1]}">{overrides}</w:numbering>'
            )
            numbering.extend(extra)
        document = ET.fromstring(source.read("word/document.xml"))
        body = document.find(W + "body")
        body.clear()
        for level, num_id, text in sequence:
            paragraph = ET.SubElement(body, W + "p")
            ppr = ET.SubElement(paragraph, W + "pPr")
            if styles:
                ET.SubElement(ppr, W + "pStyle", {W + "val": "Child"})
            else:
                num = ET.SubElement(ppr, W + "numPr")
                ET.SubElement(num, W + "ilvl", {W + "val": str(level)})
                ET.SubElement(num, W + "numId", {W + "val": str(num_id)})
            for part_index, part in enumerate(
                (text,) if isinstance(text, str) else text
            ):
                if part_index:
                    ET.SubElement(paragraph, W + "proofErr", {W + "type": "spellStart"})
                run = ET.SubElement(paragraph, W + "r")
                ET.SubElement(run, W + "t").text = part
        output = io.BytesIO()
        with ZipFile(output, "w") as target:
            for entry in source.infolist():
                if entry.filename == "word/numbering.xml":
                    value = ET.tostring(numbering)
                elif entry.filename == "word/document.xml":
                    value = ET.tostring(document)
                else:
                    value = source.read(entry.filename)
                target.writestr(entry, value)
            if styles:
                target.writestr("word/styles.xml", styles)
        return output.getvalue()


def test_french_outline_preserves_display_labels_and_quotes():
    # This reviewed Markdown contract is also exercised by the frontend renderer test.
    expected = FIXTURE.with_suffix(".md").read_text().strip()
    assert extract_text("outline.docx", FIXTURE.read_bytes())["text"] == expected


def test_nested_labels_restart_when_parent_advances():
    data = _variant(
        [
            (0, 1, "Parent"),
            (1, 1, "First"),
            (1, 1, "Second"),
            (0, 1, "Next"),
            (1, 1, "Restart"),
        ],
        level_text={1: "%1.%2)"},
        starts={0: 4, 1: 2},
    )
    assert extract_text("outline.docx", data)["text"] == (
        "IV. Parent\n\nIV.B) First\n\nIV.C) Second\n\nV. Next\n\nV.B) Restart"
    )


def test_explicit_never_restart_and_independent_numbering_instances():
    data = _variant(
        [
            (0, 1, "Parent"),
            (1, 1, "First"),
            (0, 1, "Next"),
            (1, 1, "Continue"),
            (1, 2, "New list"),
            (1, 1, "Return"),
        ],
        restart={1: 0},
        overrides="""
        <w:num w:numId="2"><w:abstractNumId w:val="0"/>
        <w:lvlOverride w:ilvl="1"><w:startOverride w:val="5"/></w:lvlOverride></w:num>""",
    )
    assert extract_text("outline.docx", data)["text"] == (
        "I. Parent\n\nA) First\n\nII. Next\n\nB) Continue\n\nE) New list\n\nC) Return"
    )


def test_instances_without_overrides_continue_their_abstract_sequence():
    # Word counts per abstract definition: a later w:num that only points at
    # the same abstractNum continues the list ("Continue numbering").
    data = _variant(
        [(0, 1, "A"), (0, 1, "B"), (0, 0, "Plain"), (0, 3, "C")],
        overrides='<w:num w:numId="3"><w:abstractNumId w:val="0"/></w:num>',
    )
    assert extract_text("outline.docx", data)["text"] == (
        "I. A\n\nII. B\n\nPlain\n\nIII. C"
    )


def test_each_explicit_restart_starts_its_own_sequence():
    # Word's "Restart numbering" writes a new w:num with a startOverride.
    restart = """
        <w:num w:numId="{}"><w:abstractNumId w:val="0"/>
        <w:lvlOverride w:ilvl="0"><w:startOverride w:val="1"/></w:lvlOverride></w:num>"""
    data = _variant(
        [(0, 1, "A"), (0, 1, "B"), (0, 2, "C"), (0, 2, "D"), (0, 3, "E")],
        overrides=restart.format(2) + restart.format(3),
    )
    assert extract_text("outline.docx", data)["text"] == (
        "I. A\n\nII. B\n\nI. C\n\nII. D\n\nI. E"
    )


def test_level_override_replaces_format_and_start():
    data = _variant(
        [(0, 2, "First"), (0, 2, "Second")],
        overrides="""
        <w:num w:numId="2"><w:abstractNumId w:val="0"/>
        <w:lvlOverride w:ilvl="0"><w:lvl w:ilvl="0"><w:start w:val="3"/>
        <w:numFmt w:val="lowerRoman"/><w:lvlText w:val="(%1)"/></w:lvl>
        <w:startOverride w:val="8"/></w:lvlOverride></w:num>""",
    )
    assert extract_text("outline.docx", data)["text"] == "(viii) First\n\n(ix) Second"


@pytest.mark.parametrize("linked_style_level", [None, 1])
def test_numbering_inherited_from_based_on_style(linked_style_level):
    styles = f"""<w:styles xmlns:w="{W[1:-1]}">
      <w:style w:type="paragraph" w:styleId="Parent"><w:pPr><w:numPr>
        <w:numId w:val="1"/><w:ilvl w:val="{0 if linked_style_level else 1}"/>
      </w:numPr></w:pPr></w:style>
      <w:style w:type="paragraph" w:styleId="Child"><w:basedOn w:val="Parent"/></w:style>
    </w:styles>"""
    data = _variant(
        [(1, 1, "First"), (1, 1, "Second")],
        styles=styles,
        linked_style_level=linked_style_level,
    )
    assert extract_text("outline.docx", data)["text"] == "A) First\n\nB) Second"


@pytest.mark.parametrize(
    "fmt,start,expected",
    [
        # A Markdown ordered list starting at 7 renders the same labels.
        ("decimal", 7, "7. First\n8. Second"),
        ("lowerLetter", 3, "c. First\n\nd. Second"),
        ("upperLetter", 27, "AA. First\n\nBB. Second"),
        ("decimalZero", 9, "09\\. First\n\n10\\. Second"),
    ],
)
def test_formats_and_non_default_starts(fmt, start, expected):
    data = _variant(
        [(0, 1, "First"), (0, 1, "Second")], formats={0: fmt}, starts={0: start}
    )
    assert extract_text("outline.docx", data)["text"] == expected


def test_ordinary_bullets_still_use_markdown_lists():
    data = _variant(
        [(0, 1, "First"), (0, 1, "Second")], formats={0: "bullet"}, level_text={0: "•"}
    )
    assert extract_text("outline.docx", data)["text"] == "- First\n- Second"


def test_text_that_looks_like_html_and_entities_is_literal():
    data = _variant(
        [(0, 0, "<<bonjour>> << salut >> <em>texte</em> &lt; GmbH & Co. > 2")]
    )
    assert extract_text("quotes.docx", data)["text"] == (
        "<&lt;bonjour>> << salut >> &lt;em>texte&lt;/em> &amp;lt; GmbH & Co. > 2"
    )


def test_markup_split_across_word_runs_stays_literal():
    # Spell-check marks split French words into separate runs; the rendered
    # text must still read "<<bonjour>> fin" and "GmbH &amp; Co" verbatim.
    data = _variant(
        [
            (0, 0, ("<<", "bonjour", ">> fin")),
            (0, 0, ("<", "/b>")),
            (0, 0, ("GmbH &am", "p; Co")),
            (0, 0, ("&", "#", "x41; & fin")),
        ]
    )
    assert extract_text("quotes.docx", data)["text"] == (
        "<&lt;bonjour>> fin\n\n&lt;/b>\n\nGmbH &amp;amp; Co\n\n&amp;#x41; & fin"
    )


def test_numbering_can_be_disabled_on_a_paragraph():
    data = _variant([(0, 1, "First"), (0, 0, "Plain"), (0, 1, "Second")])
    assert (
        extract_text("outline.docx", data)["text"] == "I. First\n\nPlain\n\nII. Second"
    )


def test_decimal_parenthesis_labels_cannot_be_renumbered_by_markdown():
    data = _variant(
        [(0, 1, "First"), (0, 1, "Second")],
        formats={0: "decimal"},
        level_text={0: "%1)"},
        starts={0: 7},
    )
    assert extract_text("outline.docx", data)["text"] == "7\\) First\n\n8\\) Second"


def test_custom_restart_level_ignores_intermediate_parent():
    data = _variant(
        [
            (0, 1, "Top"),
            (1, 1, "Parent"),
            (2, 1, "First"),
            (1, 1, "Next parent"),
            (2, 1, "Continue"),
            (0, 1, "Next top"),
            (2, 1, "Restart"),
        ],
        restart={2: 1},
    )
    assert extract_text("outline.docx", data)["text"] == (
        "I. Top\n\nA) Parent\n\n1. First\n\nB) Next parent\n\n"
        "2. Continue\n\nII. Next top\n\n1. Restart"
    )


def _paragraph(num_id, level, *runs):
    parts = "".join(
        ('<w:proofErr w:type="spellStart"/>' if index else "")
        + f'<w:r><w:t xml:space="preserve">{run}</w:t></w:r>'
        for index, run in enumerate(runs)
    )
    return (
        f'<w:p><w:pPr><w:numPr><w:ilvl w:val="{level}"/><w:numId w:val="{num_id}"/>'
        f"</w:numPr></w:pPr>{parts}</w:p>"
    )


def _with_notes(footnote, endnote):
    namespace = f'xmlns:w="{W[1:-1]}"'
    relationship = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
    content_type = "application/vnd.openxmlformats-officedocument.wordprocessingml"
    document = (
        f"<w:document {namespace}><w:body><w:p><w:r><w:t>Body</w:t></w:r>"
        '<w:r><w:footnoteReference w:id="1"/></w:r>'
        '<w:r><w:endnoteReference w:id="1"/></w:r></w:p></w:body></w:document>'
    )
    replacements = {
        "word/document.xml": document,
        "word/_rels/document.xml.rels": (
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/'
            f'relationships"><Relationship Id="rId1" Type="{relationship}/numbering" '
            f'Target="numbering.xml"/><Relationship Id="rId2" Type="{relationship}/'
            f'footnotes" Target="footnotes.xml"/><Relationship Id="rId3" '
            f'Type="{relationship}/endnotes" Target="endnotes.xml"/></Relationships>'
        ),
    }
    output = io.BytesIO()
    with ZipFile(FIXTURE) as source, ZipFile(output, "w") as target:
        for entry in source.infolist():
            value = replacements.get(entry.filename) or source.read(entry.filename)
            if entry.filename == "[Content_Types].xml":
                value = value.replace(
                    b"</Types>",
                    f'<Override PartName="/word/footnotes.xml" ContentType="'
                    f'{content_type}.footnotes+xml"/><Override PartName="/word/'
                    f'endnotes.xml" ContentType="{content_type}.endnotes+xml"/>'
                    "</Types>".encode(),
                )
            target.writestr(entry, value)
        for name, tag, body in (
            ("word/footnotes.xml", "footnote", footnote),
            ("word/endnotes.xml", "endnote", endnote),
        ):
            target.writestr(
                name,
                f'<w:{tag}s {namespace}><w:{tag} w:id="1">{body}</w:{tag}></w:{tag}s>',
            )
    return output.getvalue()


def test_footnotes_and_endnotes_keep_labels_and_quotation_marks():
    # Word shows the note lists with their own labels ("I.", "II.", "a)") and
    # the quotation marks as typed, here split by spell-check marks.
    data = _with_notes(
        _paragraph(1, 0, "Voir &lt;&lt;bonjour&gt;&gt;")
        + _paragraph(1, 0, "&lt;&lt;", "salut", "&gt;&gt; ici"),
        _paragraph(1, 3, "Fin &lt;", "/b&gt; &amp;am", "p;"),
    )
    # The notes are Markdown footnotes; their back links are dropped.
    assert extract_text("notes.docx", data)["text"] == (
        "Body[^1][^2]\n\n"
        "[^1]: I. Voir <&lt;bonjour>>\n\n    II. <&lt;salut>> ici\n\n"
        "[^2]: a) Fin &lt;/b> &amp;amp;"
    )
