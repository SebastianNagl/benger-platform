"""The parse process behind ``extract_text``: bounds, memory cap, timeout.

An upload in the project wizard once took a uvicorn worker past its
container's memory limit inside pdfplumber. Word and PDF files are now parsed
in a child process with its own address-space limit and timeout; these tests
drive that real child (real mammoth, real pdfplumber) on generated documents:
the page and unpacked-size bounds refuse before parsing, a parse that would
exceed the memory cap or the timeout fails with a coded refusal while this
process stays unharmed, and a taken parse slot answers busy.
"""

import io
import resource
import threading
import time
import zipfile
import zlib

import pytest

import services.text_extraction as te
from services.text_extraction import (
    DocumentTooLargeError,
    ExtractionBusyError,
    UnsupportedDocumentError,
    extract_text,
)

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_PKG_REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def _docx(paragraphs: int) -> bytes:
    """A Word file with ``paragraphs`` formatted paragraphs of legal prose."""
    run = '<w:r><w:rPr><w:b/></w:rPr><w:t xml:space="preserve">Der Anspruch aus § 433 BGB besteht. </w:t></w:r>'
    body = "".join(f"<w:p>{run * 6}</w:p>" for _ in range(paragraphs))
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<Relationships xmlns="{_PKG_REL_NS}">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
            'Target="word/document.xml"/></Relationships>',
        )
        zf.writestr(
            "word/document.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            f'<w:document xmlns:w="{_W_NS}"><w:body>{body}<w:sectPr/></w:body></w:document>',
        )
    return buffer.getvalue()


def _pdf(pages: int, lines: int = 1) -> bytes:
    """A text PDF with ``pages`` pages of ``lines`` lines each."""
    objects = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    kids = []
    for p in range(pages):
        page_id, content_id = 4 + 2 * p, 5 + 2 * p
        ops = b"\n".join(
            b"BT /F1 9 Tf 40 %d Td (Seite %d Zeile %d: Der Anspruch besteht.) Tj ET"
            % (780 - 14 * line, p + 1, line)
            for line in range(lines)
        )
        content = zlib.compress(ops)
        objects[content_id] = (
            b"<< /Length %d /Filter /FlateDecode >>\nstream\n" % len(content)
            + content
            + b"\nendstream"
        )
        objects[page_id] = (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            b"/Resources << /Font << /F1 3 0 R >> >> /Contents %d 0 R >>" % content_id
        )
        kids.append(page_id)
    objects[2] = (
        b"<< /Type /Pages /Kids ["
        + b" ".join(b"%d 0 R" % k for k in kids)
        + b"] /Count %d >>" % pages
    )
    out = io.BytesIO()
    out.write(b"%PDF-1.4\n")
    offsets = {}
    for i in sorted(objects):
        offsets[i] = out.tell()
        out.write(b"%d 0 obj\n" % i + objects[i] + b"\nendobj\n")
    xref = out.tell()
    size = max(objects) + 1
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % size)
    for i in range(1, size):
        out.write(b"%010d 00000 n \n" % offsets[i])
    out.write(
        b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (size, xref)
    )
    return out.getvalue()


def test_a_normal_word_file_and_pdf_come_back_unchanged():
    word = extract_text("angabe.docx", _docx(3))
    assert word["source_format"] == "docx"
    assert word["text"].count("Der Anspruch aus § 433 BGB besteht.") == 18
    assert word["warnings"] == []

    pdf = extract_text("fall.pdf", _pdf(2))
    assert pdf == {
        "text": "Seite 1 Zeile 0: Der Anspruch besteht.\n\nSeite 2 Zeile 0: Der Anspruch besteht.",
        "source_format": "pdf",
        "warnings": [],
        "flattened": [],
    }


def test_a_pdf_over_the_page_limit_is_refused_with_its_count(monkeypatch):
    monkeypatch.setattr(te, "MAX_PDF_PAGES", 3)
    assert extract_text("drei.pdf", _pdf(3))["text"].startswith("Seite 1")
    with pytest.raises(UnsupportedDocumentError) as exc:
        extract_text("vier.pdf", _pdf(4))
    assert exc.value.code == "document_too_many_pages"
    assert exc.value.params == {"pages": 4, "max_pages": 3}
    assert "4 Seiten" in exc.value.message


def test_a_word_file_whose_text_unpacks_past_the_bound_is_refused(monkeypatch):
    data = _docx(200)
    monkeypatch.setattr(te, "MAX_DOCX_XML_BYTES", 50_000)
    with pytest.raises(UnsupportedDocumentError) as exc:
        extract_text("lang.docx", data)
    assert exc.value.code == "document_too_complex"


def test_a_word_file_that_unpacks_far_past_its_size_is_refused_unread():
    # 256 MB of zeros compress to a quarter MB: refused from the archive's
    # directory, without decompressing anything.
    buffer = io.BytesIO(_docx(1))
    with zipfile.ZipFile(buffer, "a", zipfile.ZIP_DEFLATED) as zf:
        with zf.open("word/media/image1.png", "w", force_zip64=True) as member:
            chunk = bytes(16 * 1024 * 1024)
            for _ in range(16):
                member.write(chunk)
    data = buffer.getvalue()
    assert len(data) < 2 * 1024 * 1024
    started = time.monotonic()
    with pytest.raises(UnsupportedDocumentError) as exc:
        extract_text("bild.docx", data)
    assert exc.value.code == "document_too_complex"
    assert time.monotonic() - started < 10


def test_a_parse_over_the_memory_cap_fails_cleanly_and_spares_this_process(monkeypatch):
    # Under a 150 MB address-space cap (the interpreter alone maps about
    # 60 MB) mammoth cannot build the tree of a 12,000-paragraph document
    # (about 7 MB of XML, inside the size bound, ~270 MB of objects); the
    # child answers MemoryError.
    data = _docx(12000)
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        assert zf.getinfo("word/document.xml").file_size < te.MAX_DOCX_XML_BYTES
    monkeypatch.setattr(te, "PARSE_MEMORY_LIMIT_BYTES", 150 * 1024 * 1024)
    before = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    with pytest.raises(UnsupportedDocumentError) as exc:
        extract_text("gross.docx", data)
    assert exc.value.code == "document_too_complex"
    # The parse never ran here: this process's peak did not move by the
    # parse's size.
    assert resource.getrusage(resource.RUSAGE_SELF).ru_maxrss - before < 50 * 1024
    # The next upload is served as usual.
    monkeypatch.setattr(te, "PARSE_MEMORY_LIMIT_BYTES", 512 * 1024 * 1024)
    assert extract_text("angabe.docx", _docx(1))["source_format"] == "docx"


def test_a_parse_over_the_timeout_is_stopped(monkeypatch):
    monkeypatch.setattr(te, "PARSE_TIMEOUT_SECONDS", 1)
    started = time.monotonic()
    with pytest.raises(UnsupportedDocumentError) as exc:
        extract_text("langsam.pdf", _pdf(80, lines=50))
    assert exc.value.code == "document_too_complex"
    assert time.monotonic() - started < 10


def test_a_failure_inside_the_parser_is_reported_as_an_error():
    with pytest.raises(RuntimeError) as exc:
        extract_text("kaputt.docx", b"PK\x03\x04 not really a zip")
    assert "BadZipFile" in str(exc.value)


def test_no_free_parse_slot_answers_busy(monkeypatch):
    slots = threading.BoundedSemaphore(1)
    slots.acquire()
    monkeypatch.setattr(te, "_parse_slots", slots)
    monkeypatch.setattr(te, "PARSE_SLOT_WAIT_SECONDS", 0.05)
    with pytest.raises(ExtractionBusyError):
        extract_text("fall.pdf", _pdf(1))
    # Plain text needs no parse slot.
    assert extract_text("a.txt", b"Text")["text"] == "Text"


def test_the_size_limit_is_a_coded_value_error():
    with pytest.raises(DocumentTooLargeError) as exc:
        extract_text("gross.pdf", b"x" * (te.MAX_EXTRACT_BYTES + 1))
    assert isinstance(exc.value, ValueError)
    assert exc.value.code == "document_too_large"
    assert exc.value.params == {"max_mb": 15}
    assert str(exc.value) == "Document exceeds the 15 MB limit."
