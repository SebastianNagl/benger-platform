"""Word formatting in the extracted Markdown (``services.docx_markdown``).

The Word cases run the parse itself (``_parse``, as the parse process runs it)
through real mammoth on small generated documents: tables, footnotes and
endnotes, underline and the other marks, bold inside a word, nested lists, and
the ``flattened`` report of what Markdown cannot hold. The escaping cases feed
mammoth-shaped HTML to :func:`html_to_markdown` directly. The frontend test
``src/lib/__tests__/docxMarkdown.test.ts`` renders the same Markdown with the
real Markdown renderer and the editor.
"""

import io
import zipfile
from xml.sax.saxutils import escape

import pytest

pytest.importorskip("mammoth")

import services.text_extraction as te  # noqa: E402
from services.docx_markdown import FLATTENED_MESSAGES, html_to_markdown  # noqa: E402

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
R_NS = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PKG = "http://schemas.openxmlformats.org/package/2006/relationships"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
MAIN = "application/vnd.openxmlformats-officedocument.wordprocessingml."

HEADING_STYLES = (
    '<w:style w:type="paragraph" w:styleId="Heading1"><w:name w:val="heading 1"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
)


def _docx(body, numbering=None, footnotes=None, endnotes=None, styles=HEADING_STYLES):
    """A Word file with ``body`` and the optional parts."""
    parts = {
        "word/document.xml": (
            f'<w:document xmlns:w="{W_NS}" xmlns:r="{R_NS}"><w:body>{body}'
            "<w:sectPr/></w:body></w:document>"
        )
    }
    overrides = [("/word/document.xml", MAIN + "document.main+xml")]
    relationships = []
    for name, xml in (
        ("numbering", numbering),
        ("styles", styles),
        ("footnotes", footnotes),
        ("endnotes", endnotes),
    ):
        if xml is None:
            continue
        parts[f"word/{name}.xml"] = f'<w:{name} xmlns:w="{W_NS}">{xml}</w:{name}>'
        overrides.append((f"/word/{name}.xml", MAIN + name + "+xml"))
        relationships.append(
            f'<Relationship Id="rId{name}" Type="{REL}{name}" Target="{name}.xml"/>'
        )
    content_types = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        + "".join(f'<Override PartName="{p}" ContentType="{c}"/>' for p, c in overrides)
        + "</Types>"
    )
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", content_types)
        archive.writestr(
            "_rels/.rels",
            f'<Relationships xmlns="{PKG}"><Relationship Id="rId1" '
            f'Type="{REL}officeDocument" Target="word/document.xml"/></Relationships>',
        )
        for name, xml in parts.items():
            archive.writestr(name, xml)
        archive.writestr(
            "word/_rels/document.xml.rels",
            f'<Relationships xmlns="{PKG}">{"".join(relationships)}</Relationships>',
        )
    return buffer.getvalue()


_RUN_PROPERTIES = {
    "b": "<w:b/>",
    "i": "<w:i/>",
    "u": '<w:u w:val="single"/>',
    "strike": "<w:strike/>",
    "sup": '<w:vertAlign w:val="superscript"/>',
    "sub": '<w:vertAlign w:val="subscript"/>',
}


def r(text, *marks):
    props = "".join(_RUN_PROPERTIES[m] for m in marks)
    props = f"<w:rPr>{props}</w:rPr>" if props else ""
    return f'<w:r>{props}<w:t xml:space="preserve">{escape(text)}</w:t></w:r>'


def p(*runs, style=None, num=None):
    props = ""
    if style:
        props += f'<w:pStyle w:val="{style}"/>'
    if num:
        props += (
            f'<w:numPr><w:ilvl w:val="{num[1]}"/><w:numId w:val="{num[0]}"/></w:numPr>'
        )
    props = f"<w:pPr>{props}</w:pPr>" if props else ""
    return f"<w:p>{props}{''.join(r(x) if isinstance(x, str) else x[0] for x in runs)}</w:p>"


def run(text, *marks):
    """A formatted run inside :func:`p` (plain strings are plain runs)."""
    return (r(text, *marks),)


def _note(kind, number):
    """A footnote or endnote reference inside :func:`p`."""
    return (f'<w:r><w:{kind}Reference w:id="{number}"/></w:r>',)


def cell(*paragraphs, span=None, merge=None):
    props = ""
    if span:
        props += f'<w:gridSpan w:val="{span}"/>'
    if merge == "start":
        props += '<w:vMerge w:val="restart"/>'
    elif merge == "continue":
        props += "<w:vMerge/>"
    props = f"<w:tcPr>{props}</w:tcPr>" if props else ""
    return f"<w:tc>{props}{''.join(paragraphs) or '<w:p/>'}</w:tc>"


def row(*cells, header=False):
    props = "<w:trPr><w:tblHeader/></w:trPr>" if header else ""
    return f"<w:tr>{props}{''.join(cells)}</w:tr>"


def table(*rows):
    return f"<w:tbl>{''.join(rows)}</w:tbl>"


def numbering(*lists):
    """One Word list per entry, each a list of ``(format, level text)`` per level."""
    out = ""
    for index, levels in enumerate(lists):
        out += f'<w:abstractNum w:abstractNumId="{index}">'
        for level, (fmt, text) in enumerate(levels):
            out += (
                f'<w:lvl w:ilvl="{level}"><w:start w:val="1"/>'
                f'<w:numFmt w:val="{fmt}"/><w:lvlText w:val="{text}"/></w:lvl>'
            )
        out += "</w:abstractNum>"
    for index in range(len(lists)):
        out += (
            f'<w:num w:numId="{index + 1}"><w:abstractNumId w:val="{index}"/></w:num>'
        )
    return out


def _convert(data):
    out = te._parse("loesung.docx", data)
    return out["text"], [notice["code"] for notice in out["flattened"]]


# ---------------------------------------------------------------------------
# Tables
# ---------------------------------------------------------------------------


def test_a_table_becomes_a_gfm_table():
    text, flattened = _convert(
        _docx(
            p("Prüfungsschema:")
            + table(
                row(cell(p("Merkmal")), cell(p("Ergebnis")), header=True),
                row(cell(p(run("Angebot", "b"))), cell(p("liegt vor | § 145 BGB"))),
                row(cell(p("Annahme")), cell()),
            )
        )
    )
    assert text == (
        "Prüfungsschema:\n\n"
        "| Merkmal | Ergebnis |\n"
        "| --- | --- |\n"
        "| **Angebot** | liegt vor \\| § 145 BGB |\n"
        "| Annahme |  |"
    )
    assert flattened == []


def test_a_table_without_header_row_uses_its_first_row():
    text, _ = _convert(
        _docx(table(row(cell(p("a")), cell(p("b"))), row(cell(p("c")), cell(p("d")))))
    )
    assert text == "| a | b |\n| --- | --- |\n| c | d |"


def test_merged_cells_are_split_and_reported():
    text, flattened = _convert(
        _docx(
            table(
                row(cell(p("Anspruch"), span=2), cell(p("Ergebnis"))),
                row(
                    cell(p("K gegen V"), merge="start"), cell(p("§ 433")), cell(p("+"))
                ),
                row(cell(merge="continue"), cell(p("§ 280")), cell(p("-"))),
            )
        )
    )
    assert text == (
        "| Anspruch |  | Ergebnis |\n"
        "| --- | --- | --- |\n"
        "| K gegen V | § 433 | + |\n"
        "|  | § 280 | - |"
    )
    assert flattened == ["merged_cells"]


def test_paragraphs_and_lists_in_a_cell_are_joined_and_reported():
    num = numbering([("bullet", "•")])
    text, flattened = _convert(
        _docx(
            table(
                row(cell(p("Kopf")), cell(p("Zweiter"))),
                row(
                    cell(p("Erster Absatz."), p("Zweiter Absatz.")),
                    cell(p("eins", num=(1, 0)), p("zwei", num=(1, 0))),
                ),
            ),
            numbering=num,
        )
    )
    assert text.splitlines()[2] == "| Erster Absatz. Zweiter Absatz. | - eins - zwei |"
    assert flattened == ["cell_paragraphs"]


def test_a_table_inside_a_table_becomes_text_and_is_reported():
    inner = table(row(cell(p("innen a")), cell(p("innen b"))))
    text, flattened = _convert(
        _docx(table(row(cell(p("Kopf"))), row(f"<w:tc>{p('vor')}{inner}<w:p/></w:tc>")))
    )
    assert text == "| Kopf |\n| --- |\n| vor innen a innen b |"
    assert "nested_table" in flattened


# ---------------------------------------------------------------------------
# Footnotes and endnotes
# ---------------------------------------------------------------------------


def test_footnotes_and_endnotes_become_gfm_footnotes():
    footnotes = (
        '<w:footnote w:id="1">'
        + p("Vgl. ", run("Medicus", "i"), ", BGB AT, Rn. 1.")
        + p("Zweiter Absatz der Fußnote.")
        + "</w:footnote>"
        + f'<w:footnote w:id="2">{p("A.A. BGH NJW 2020, 1.")}</w:footnote>'
    )
    endnotes = f'<w:endnote w:id="1">{p("Endnote.")}</w:endnote>'
    text, flattened = _convert(
        _docx(
            p("Die h.M.", _note("footnote", 1), " folgt dem.")
            + p("Anders", _note("footnote", 2), " und", _note("endnote", 1)),
            footnotes=footnotes,
            endnotes=endnotes,
        )
    )
    assert text == (
        "Die h.M.[^1] folgt dem.\n\n"
        "Anders[^2] und[^3]\n\n"
        "[^1]: Vgl. *Medicus*, BGB AT, Rn. 1.\n\n"
        "    Zweiter Absatz der Fußnote.\n\n"
        "[^2]: A.A. BGH NJW 2020, 1.\n\n"
        "[^3]: Endnote."
    )
    assert "↑" not in text
    assert flattened == []


# ---------------------------------------------------------------------------
# Character formatting
# ---------------------------------------------------------------------------


def test_underline_strikethrough_and_superscript_are_kept():
    text, flattened = _convert(
        _docx(
            p(
                run("Obersatz", "u"),
                ": K könnte ",
                run("keinen", "strike"),
                " einen Anspruch haben, 10 m",
                run("2", "sup"),
                ".",
            )
        )
    )
    assert (
        text
        == "<u>Obersatz</u>: K könnte ~~keinen~~ einen Anspruch haben, 10 m<sup>2</sup>."
    )
    assert flattened == []


def test_subscript_becomes_plain_text_and_is_reported():
    text, flattened = _convert(_docx(p("H", run("2", "sub"), "O")))
    assert text == "H2O"
    assert flattened == ["subscript"]


def test_bold_inside_a_word_is_written_so_markdown_parses_it():
    # mammoth's Markdown writer used "__", which CommonMark ignores inside a word.
    text, _ = _convert(
        _docx(
            p(
                "Kauf",
                run("vertrag", "b"),
                "sschluss und ",
                run("Angebot", "b", "i"),
                ".",
            )
        )
    )
    assert text == "Kauf**vertrag**sschluss und ***Angebot***."
    assert "__" not in text


@pytest.mark.parametrize(
    "runs, expected",
    [
        # Whitespace at the edges of a mark moves out of it.
        (("Der ", run(" Anspruch ", "b"), "besteht"), "Der **Anspruch** besteht"),
        # "Wort**(x)**" would not parse: the punctuation leaves the mark.
        (("Wort", run("(fett)", "b"), "teil"), "Wort(**fett**)teil"),
        # Next to whitespace or punctuation the punctuation stays bold.
        (("Vgl. ", run("(fett)", "b"), " hier"), "Vgl. **(fett)** hier"),
        (("x„", run("Zitat", "b"), "“y"), "x„**Zitat**“y"),
        (("Satz ", run("   ", "b"), "Ende"), "Satz Ende"),
        ((run("a", "b"), run("b", "i")), "**a***b*"),
    ],
)
def test_bold_and_italic_edges_follow_the_emphasis_rules(runs, expected):
    text, _ = _convert(_docx(p(*runs)))
    assert text == expected


# ---------------------------------------------------------------------------
# Lists
# ---------------------------------------------------------------------------


def test_nested_bullets_keep_their_levels():
    num = numbering([("bullet", "•"), ("bullet", "o"), ("bullet", "▪")])
    text, flattened = _convert(
        _docx(
            p("Eins", num=(1, 0))
            + p("Unterpunkt", num=(1, 1))
            + p("Tiefer", num=(1, 2))
            + p("Zwei", num=(1, 0)),
            numbering=num,
        )
    )
    assert text == "- Eins\n  - Unterpunkt\n    - Tiefer\n- Zwei"
    assert flattened == []


def test_a_decimal_list_nests_its_lettered_items():
    # "1." can be a Markdown list marker, "a)" cannot: the lettered items stay
    # paragraphs that start with their Word label, inside the numbered item.
    num = numbering([("decimal", "%1."), ("lowerLetter", "%2)"), ("bullet", "•")])
    text, flattened = _convert(
        _docx(
            p("Angebot", num=(1, 0))
            + p("Willenserklärung", num=(1, 1))
            + p("Zugang", num=(1, 1))
            + p("Stichwort", num=(1, 2))
            + p("Annahme", num=(1, 0))
            + p("Danach weiter."),
            numbering=num,
        )
    )
    assert text == (
        "1. Angebot\n\n"
        "   a) Willenserklärung\n\n"
        "   b) Zugang\n"
        "   - Stichwort\n\n"
        "2. Annahme\n\n"
        "Danach weiter."
    )
    # The bullet under "b)" lost its indentation.
    assert flattened == ["nested_list"]


def test_a_legal_outline_keeps_its_labels_and_reports_lost_indentation():
    num = numbering(
        [
            ("upperLetter", "%1."),
            ("upperRoman", "%2."),
            ("decimal", "%3."),
            ("lowerLetter", "%4)"),
        ]
    )
    text, flattened = _convert(
        _docx(
            p("Anspruch aus § 433 II BGB", num=(1, 0))
            + p("Kaufvertrag", num=(1, 1))
            + p("Angebot", num=(1, 2))
            + p("Erklärung", num=(1, 3))
            + p("Annahme", num=(1, 2))
            + p("Ergebnis", num=(1, 1)),
            numbering=num,
        )
    )
    assert text == (
        "A. Anspruch aus § 433 II BGB\n\n"
        "I. Kaufvertrag\n\n"
        "1. Angebot\n\n"
        "   a) Erklärung\n\n"
        "2. Annahme\n\n"
        "II. Ergebnis"
    )
    assert flattened == ["nested_list"]


def test_a_numbered_heading_keeps_its_label_in_the_heading():
    num = numbering([("upperLetter", "%1."), ("upperRoman", "%2.")])
    text, flattened = _convert(
        _docx(
            p("Zulässigkeit", style="Heading1", num=(1, 0))
            + p("Zuständigkeit", style="Heading2", num=(1, 1))
            + p("Das Gericht ist zuständig."),
            numbering=num,
        )
    )
    assert (
        text == "# A. Zulässigkeit\n\n## I. Zuständigkeit\n\nDas Gericht ist zuständig."
    )
    assert flattened == []


def _outline(text, level):
    """A paragraph that is a heading only through its own outline level."""
    return f'<w:p><w:pPr><w:outlineLvl w:val="{level}"/></w:pPr>{r(text)}</w:p>'


CUSTOM_HEADING_STYLES = HEADING_STYLES + (
    # A house style derived from a built-in heading, as law faculties use.
    '<w:style w:type="paragraph" w:styleId="LsgGliederung">'
    '<w:name w:val="Lösung Gliederung"/><w:basedOn w:val="Heading2"/></w:style>'
    '<w:style w:type="paragraph" w:styleId="LsgUnter">'
    '<w:name w:val="Lösung Unterpunkt"/><w:basedOn w:val="LsgGliederung"/></w:style>'
    # A style that is a heading only through its outline level.
    '<w:style w:type="paragraph" w:styleId="Ebene3"><w:name w:val="Ebene 3"/>'
    '<w:pPr><w:outlineLvl w:val="2"/></w:pPr></w:style>'
    '<w:style w:type="paragraph" w:styleId="Heading7"><w:name w:val="heading 7"/></w:style>'
)


def test_headings_from_custom_styles_and_outline_levels_become_headings():
    # Word shows each of these in its navigation pane at the given level:
    # a style based on Heading 2 (directly or through another style) is a
    # level-2 heading, outline level n (0-based in the XML) is heading n+1.
    text, flattened = _convert(
        _docx(
            p("Begründetheit", style="LsgGliederung")
            + p("Anspruchsgrundlage", style="LsgUnter")
            + p("Einwendungen", style="Ebene3")
            + _outline("Ergebnis", 0)
            + _outline("Hilfsgutachten", 3)
            + p("Fließtext"),
            styles=CUSTOM_HEADING_STYLES,
        )
    )
    assert text == (
        "## Begründetheit\n\n## Anspruchsgrundlage\n\n### Einwendungen\n\n"
        "# Ergebnis\n\n#### Hilfsgutachten\n\nFließtext"
    )
    assert flattened == []


def test_a_numbered_custom_style_heading_keeps_its_label_in_the_heading():
    num = numbering([("upperLetter", "%1."), ("upperRoman", "%2.")])
    text, _flattened = _convert(
        _docx(
            p("Zulässigkeit", style="LsgGliederung", num=(1, 1)),
            numbering=num,
            styles=CUSTOM_HEADING_STYLES,
        )
    )
    assert text == "## I. Zulässigkeit"


def test_headings_deeper_than_markdown_allows_stay_paragraphs_and_are_reported():
    # Markdown has six heading levels; Word has nine.
    text, flattened = _convert(
        _docx(
            p("Siebte Ebene", style="Heading7") + _outline("Achte Ebene", 7),
            styles=CUSTOM_HEADING_STYLES,
        )
    )
    assert text == "Siebte Ebene\n\nAchte Ebene"
    assert flattened == ["deep_heading"]


def test_body_text_outline_level_is_not_a_heading():
    # Outline level 9 is Word's "body text".
    text, flattened = _convert(_docx(_outline("Fließtext", 9)))
    assert text == "Fließtext"
    assert flattened == []


def test_every_flattened_code_has_a_message_addressing_the_student_informally():
    for code, message in FLATTENED_MESSAGES.items():
        assert message.endswith("."), code
        assert " Sie " not in f" {message} ", code


# ---------------------------------------------------------------------------
# Escaping (mammoth-shaped HTML)
# ---------------------------------------------------------------------------


def _md(html):
    return html_to_markdown(html)[0]


@pytest.mark.parametrize(
    "text, expected",
    [
        # Prose punctuation reaches judges and graders without escapes.
        ("Die Klage ist begründet.", "Die Klage ist begründet."),
        ("§ 433 Abs. 1 S. 2", "§ 433 Abs. 1 S. 2"),
        ("(1) Der Verkäufer", "(1) Der Verkäufer"),
        ("§§ 433-435 {a} Satz!", "§§ 433-435 {a} Satz!"),
        ("Nr. 3 #1 und 2 + 2", "Nr. 3 #1 und 2 + 2"),
        # What would start Markdown syntax stays text.
        ("1. Teil", "1\\. Teil"),
        ("  12. Abschnitt", "12\\. Abschnitt"),
        ("7) Siebtens", "7\\) Siebtens"),
        ("- kein Spiegelstrich", "\\- kein Spiegelstrich"),
        ("+ kein Spiegelstrich", "\\+ kein Spiegelstrich"),
        ("# keine Überschrift", "\\# keine Überschrift"),
        ("> kein Zitat", "\\> kein Zitat"),
        (
            "*nicht fett* _nicht kursiv_ `kein Code`",
            "\\*nicht fett\\* \\_nicht kursiv\\_ \\`kein Code\\`",
        ),
        ("~nicht durchgestrichen~", "\\~nicht durchgestrichen\\~"),
        ("[kein Link](x)", "\\[kein Link\\](x)"),
        ("C:\\. Ende", "C:\\\\. Ende"),
        # A pipe is only syntax in a table.
        ("a | b", "a | b"),
    ],
)
def test_text_is_escaped_only_where_it_starts_syntax(text, expected):
    assert _md(f"<p>{escape(text)}</p>") == expected


def test_a_line_after_a_break_is_escaped_like_a_paragraph_start():
    assert _md("<p>Erstens.<br />- zweitens<br />3. drittens</p>") == (
        "Erstens.\\\n\\- zweitens\\\n3\\. drittens"
    )


@pytest.mark.parametrize(
    "html, expected",
    [
        ("<p>&lt;&lt;bonjour&gt;&gt; « salut »</p>", "<&lt;bonjour>> « salut »"),
        (
            "<p>&lt;em&gt;texte&lt;/em&gt; &amp;lt; GmbH &amp; Co. &gt; 2</p>",
            "&lt;em>texte&lt;/em> &amp;lt; GmbH & Co. > 2",
        ),
        ("<p>a &lt;</p>", "a &lt;"),
    ],
)
def test_text_that_looks_like_html_stays_text(html, expected):
    assert _md(html) == expected


@pytest.mark.parametrize(
    "html, expected",
    [
        # Bookmarks and the table of contents mean nothing outside Word.
        ('<p><a id="_Toc179377815"></a>A. Zulässigkeit</p>', "A. Zulässigkeit"),
        (
            '<p><a href="#_Toc179377816">A.\tZulässigkeit\t3</a></p>',
            "A. Zulässigkeit 3",
        ),
        ('<p><a href="#_Ref2">Siehe [1]</a></p>', "Siehe \\[1\\]"),
        (
            '<p><a href="https://example.org/#frag">extern</a></p>',
            "[extern](https://example.org/#frag)",
        ),
        (
            '<p><a href="https://www.gesetze-bayern.de/">Gesetz</a></p>',
            "[Gesetz](https://www.gesetze-bayern.de/)",
        ),
        (
            '<p><a href="https://x.org/a(1)">p</a> und (2)</p>',
            "[p](https://x.org/a\\(1\\)) und (2)",
        ),
        (
            '<p><a href="https://x.org/a b">Lücke</a></p>',
            "[Lücke](https://x.org/a%20b)",
        ),
        (
            '<p><a href="https://x.org">Link <strong>fett</strong></a></p>',
            "[Link **fett**](https://x.org)",
        ),
        (
            '<p><img src="data:image/png;base64,AAAA" alt="Skizze [1]" /></p>',
            "![Skizze \\[1\\]](data:image/png;base64,AAAA)",
        ),
    ],
)
def test_links_anchors_and_images(html, expected):
    assert _md(html) == expected


@pytest.mark.parametrize(
    "html, expected",
    [
        # CommonMark: <p><em>Lies <strong>dies</strong></em> jetzt</p>
        (
            "<p><em>Lies <strong>dies</strong></em> jetzt</p>",
            "*Lies **dies*** jetzt",
        ),
        # CommonMark: <p><strong><a href="a">A</a> und <a href="b">B</a></strong></p>
        (
            '<p><strong><a href="a">A</a> und <a href="b">B</a></strong></p>',
            "**[A](a) und [B](b)**",
        ),
        # CommonMark: <p><strong>Siehe <a href="x">Urteil</a> dazu</strong></p>
        (
            '<p><strong>Siehe <a href="x">Urteil</a> dazu</strong></p>',
            "**Siehe [Urteil](x) dazu**",
        ),
        # CommonMark + GFM strikethrough: <p><del>alt <strong>fett</strong> text</del></p>
        (
            "<p><s>alt <strong>fett</strong> text</s></p>",
            "~~alt **fett** text~~",
        ),
        # Bold-italic Word run then an italic run: italic lasts longer, so it
        # is outermost. CommonMark: <p><em><strong>a</strong>b</em></p>
        (
            "<p><strong><em>a</em></strong><em>b</em></p>",
            "***a**b*",
        ),
    ],
)
def test_marks_nest_as_they_open_so_no_delimiter_is_left_over(html, expected):
    # The wrong output closed and reopened the outer mark at the inner one's
    # edge (``*Lies ****dies***``, ``[**A**](a)** und **``), which CommonMark
    # shows as literal asterisks.
    assert _md(html) == expected


@pytest.mark.parametrize(
    "html, expected",
    [
        # Word: italic "Lies dies" crossing bold "dies jetzt".
        # CommonMark: <p><em>Lies <strong>dies</strong></em> <strong>jetzt</strong></p>
        (
            "<p><em>Lies </em><strong><em>dies</em> jetzt</strong></p>",
            "*Lies **dies*** **jetzt**",
        ),
        # CommonMark: <p><strong>a <em>b</em></strong> <em>c</em></p>
        (
            "<p><strong>a <em>b</em></strong><em> c</em></p>",
            "**a *b*** *c*",
        ),
    ],
)
def test_crossing_marks_reopen_where_markdown_can_open_them(html, expected):
    # Markdown cannot cross marks, so one is closed and reopened; reopened
    # before the space (``*Lies **dies***** jetzt**``), CommonMark showed
    # the asterisks literally and the reopened text lost its mark.
    assert _md(html) == expected


# ---------------------------------------------------------------------------
# Contract with the frontend renderers
# ---------------------------------------------------------------------------

# The frontend test src/lib/__tests__/docxMarkdown.test.ts renders exactly this
# Markdown in the Markdown views and round-trips it through the editor.
FORMATTED_SOLUTION = (
    "# Lösung\n\n"
    "<u>Obersatz</u>: K könnte gegen V einen Anspruch auf **Kaufpreis**zahlung haben[^1].\n\n"
    "1. Angebot\n\n"
    "   a) Willenserklärung\n\n"
    "   b) Zugang\n\n"
    "2. Annahme\n\n"
    "- Gegenrechte\n"
    "  - ~~verjährt~~\n\n"
    "| Merkmal | Ergebnis |\n"
    "| --- | --- |\n"
    "| Fläche | 10 m<sup>2</sup> |\n\n"
    "[^1]: Vgl. § 433 II BGB."
)


def test_a_formatted_solution_comes_out_as_the_frontend_contract():
    num = numbering(
        [("decimal", "%1."), ("lowerLetter", "%2)")], [("bullet", "•"), ("bullet", "o")]
    )
    data = _docx(
        p("Lösung", style="Heading1")
        + p(
            run("Obersatz", "u"),
            ": K könnte gegen V einen Anspruch auf ",
            run("Kaufpreis", "b"),
            "zahlung haben",
            _note("footnote", 1),
            ".",
        )
        + p("Angebot", num=(1, 0))
        + p("Willenserklärung", num=(1, 1))
        + p("Zugang", num=(1, 1))
        + p("Annahme", num=(1, 0))
        + p("Gegenrechte", num=(2, 0))
        + p(run("verjährt", "strike"), num=(2, 1))
        + table(
            row(cell(p("Merkmal")), cell(p("Ergebnis")), header=True),
            row(cell(p("Fläche")), cell(p("10 m", run("2", "sup")))),
        ),
        numbering=num,
        footnotes=f'<w:footnote w:id="1">{p("Vgl. § 433 II BGB.")}</w:footnote>',
    )
    assert _convert(data) == (FORMATTED_SOLUTION, [])


def test_a_short_row_beside_a_merged_cell_keeps_its_columns():
    # mammoth leaves out the cells merged from above; the row is filled up so
    # its own cells stay in their columns.
    html = (
        '<table><tr><td>a</td><td rowspan="2">b</td><td>c</td></tr>'
        "<tr><td>d</td></tr><tr><td>e</td><td>f</td><td>g</td></tr></table>"
    )
    markdown, flattened = html_to_markdown(html)
    assert markdown == "| a | b | c |\n| --- | --- | --- |\n| d |  |  |\n| e | f | g |"
    assert flattened == ["merged_cells"]
    markdown, _ = html_to_markdown(
        '<table><tr><td rowspan="2">a</td><td>b</td><td rowspan="2">c</td></tr>'
        "<tr><td>d</td></tr></table>"
    )
    assert markdown == "| a | b | c |\n| --- | --- | --- |\n|  | d |  |"
