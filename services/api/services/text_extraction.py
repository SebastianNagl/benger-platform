"""Document text extraction for comfortable exam setup (issue #35).

Law students set up training cases from a Word file, a text-layer PDF, or
pasted text — one document per field (Angabe, Musterlösung, optional rubric /
Gliederung). This module turns an uploaded document into plain text/markdown
the student can review and edit in the editor.

Supported (communicated explicitly in the UI):
- ``.docx`` (Word) via python-mammoth's HTML and :mod:`services.docx_markdown`
  → Markdown with tables, footnotes, underline and nested lists (fits the
  Milkdown editors); what Markdown cannot hold is reported as ``flattened``.
- text-layer ``.pdf`` via pdfplumber.
- ``.txt`` / ``.md`` plain text.

Deliberately NOT supported (fails loud, no silent OCR): image-only / scanned
PDFs with no text layer. The caller maps :class:`UnsupportedDocumentError` to a
422 with a clear German message so the student knows to paste the text or
upload a searchable version instead.

The parsers need far more memory than the file is large: pdfplumber kept every
parsed page (a 300-page PDF of 0.3 MB took 1.9 GB), and mammoth builds its
whole document tree in Python objects (about 38 MB per MB of document XML).
Parsed inside the API, one such upload took a uvicorn worker past its
container's memory limit. So :func:`extract_text` parses Word and PDF files in
a child process with its own address-space limit, CPU limit and timeout, at
most :data:`PARSE_CONCURRENCY` at a time per API process, and refuses files
over the size, page and unpacked-size bounds before the parser builds
anything. A child that still runs out answers a coded refusal; the API process
itself never holds the parse.

The parse itself touches no DB and no HTTP, so it unit-tests against fixture
files directly.
"""

import io
import json
import logging
import os
import subprocess
import sys
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

# Hard cap on the document size we will parse (defense-in-depth; the endpoint
# also enforces it before reading the whole body). Documents for a single exam
# field are small; 15 MB is generous.
MAX_EXTRACT_BYTES = 15 * 1024 * 1024

# Bounds checked in the parse process before the parser builds anything.
# 300 PDF pages are far more than any exam document; a PDF page costs the
# parser time, not memory, once each page is released after reading.
MAX_PDF_PAGES = 300
# Uncompressed size of a Word file's text parts (body, footnotes, endnotes).
# mammoth needs about 38 MB of memory per MB of this XML; 12 MB is several
# hundred pages of formatted text.
MAX_DOCX_XML_BYTES = 12 * 1024 * 1024
# Uncompressed size of all parts together (images are embedded in the text),
# so a small archive cannot unpack into gigabytes.
MAX_DOCX_UNPACKED_BYTES = 100 * 1024 * 1024
_DOCX_TEXT_PARTS = ("word/document.xml", "word/footnotes.xml", "word/endnotes.xml")

# The parse process: address-space limit, seconds of wall time, and how many
# run at once in one API process. With two uvicorn workers per pod that is at
# most 2 x 512 MB next to the workers themselves, under the pod's 3 GiB.
PARSE_MEMORY_LIMIT_BYTES = 512 * 1024 * 1024
PARSE_TIMEOUT_SECONDS = 90
PARSE_CONCURRENCY = 1
# How long a request waits for a free parse slot before it is told to retry.
PARSE_SLOT_WAIT_SECONDS = 60

_parse_slots = threading.BoundedSemaphore(PARSE_CONCURRENCY)
# The directory that holds the ``services`` package: the parse process runs
# ``python -m services.text_extraction`` from there.
_API_ROOT = Path(__file__).resolve().parent.parent

_DOCX_EXTS = {".docx"}
_PDF_EXTS = {".pdf"}
_TEXT_EXTS = {".txt", ".md", ".markdown", ".text"}


class UnsupportedDocumentError(Exception):
    """Raised when a document cannot be extracted losslessly.

    ``code`` is a machine-readable token the frontend maps to localized copy;
    ``message`` is a human-readable fallback; ``params`` are the values the
    localized text needs (a page count, a maximum).
    """

    def __init__(self, code: str, message: str, params: dict | None = None):
        self.code = code
        self.message = message
        self.params = dict(params or {})
        super().__init__(message)


class DocumentTooLargeError(ValueError):
    """The upload exceeds :data:`MAX_EXTRACT_BYTES` (answered with a 413).

    A ``ValueError``, as before, so callers that map ``ValueError`` to a 413
    keep working; ``code`` and ``params`` follow the coded-error shape.
    """

    code = "document_too_large"

    def __init__(self):
        max_mb = MAX_EXTRACT_BYTES // (1024 * 1024)
        self.params = {"max_mb": max_mb}
        self.message = (
            f"Die Datei ist zu groß (höchstens {max_mb} MB). Bitte eine "
            "kleinere Datei hochladen oder den Text direkt einfügen."
        )
        super().__init__(f"Document exceeds the {max_mb} MB limit.")


class ExtractionBusyError(UnsupportedDocumentError):
    """Every parse slot of this API process stayed taken.

    The extract-text route answers it with a 503; a caller that only knows
    :class:`UnsupportedDocumentError` still gets a coded refusal.
    """

    def __init__(self):
        super().__init__(
            code="extraction_busy",
            message=(
                "Gerade werden andere Dokumente verarbeitet. Bitte in einem "
                "Moment erneut versuchen."
            ),
        )


def _too_complex() -> UnsupportedDocumentError:
    return UnsupportedDocumentError(
        code="document_too_complex",
        message=(
            "Das Dokument ist zu umfangreich, um den Text auszulesen. Bitte "
            "eine kürzere Fassung hochladen oder den Text direkt einfügen."
        ),
    )


def _check_docx_size(data: bytes, max_xml: int, max_unpacked: int) -> None:
    """Refuse a Word file whose parts unpack past the bounds, from the
    archive's directory alone (nothing is decompressed). A broken archive is
    left to mammoth, which reports it as before."""
    import zipfile

    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        return
    with archive:
        infos = archive.infolist()
    text_size = sum(i.file_size for i in infos if i.filename in _DOCX_TEXT_PARTS)
    if text_size > max_xml or sum(i.file_size for i in infos) > max_unpacked:
        raise _too_complex()


def _extract_docx(data: bytes) -> tuple[str, list[str]]:
    """Markdown of a Word file and the codes of content whose form Markdown
    could not keep (:data:`services.docx_markdown.FLATTENED_MESSAGES`)."""
    import mammoth

    from services.docx_markdown import STYLE_MAP, html_to_markdown
    from services.docx_numbering import materialize_numbering

    result = mammoth.convert_to_html(
        io.BytesIO(materialize_numbering(data)), style_map=STYLE_MAP
    )
    return html_to_markdown(result.value or "")


def _extract_pdf(data: bytes, max_pages: int = MAX_PDF_PAGES) -> str:
    import pdfplumber

    parts: list[str] = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        pages = len(pdf.pages)
        if pages > max_pages:
            raise UnsupportedDocumentError(
                code="document_too_many_pages",
                message=(
                    f"Das PDF hat {pages} Seiten; ausgelesen werden höchstens "
                    f"{max_pages}. Bitte nur den benötigten Teil hochladen oder "
                    "den Text direkt einfügen."
                ),
                params={"pages": pages, "max_pages": max_pages},
            )
        for page in pdf.pages:
            txt = page.extract_text() or ""
            if txt:
                parts.append(txt)
            # pdfplumber keeps each page's parsed objects until the page is
            # closed: without this a long PDF holds all of them at once.
            close = getattr(page, "close", None)
            if close:
                close()
    text = "\n\n".join(parts).strip()
    if not text:
        # No extractable text layer → almost certainly a scanned/image PDF.
        # Fail loud rather than silently returning an empty Angabe.
        raise UnsupportedDocumentError(
            code="pdf_no_text_layer",
            message=(
                "Dieses PDF enthält keine Textebene (vermutlich ein Scan). "
                "Bitte den Text direkt einfügen oder eine durchsuchbare "
                "PDF-Version hochladen."
            ),
        )
    return text


def _extract_text(data: bytes) -> str:
    # utf-8 with a permissive fallback so an odd encoding doesn't hard-fail.
    try:
        return data.decode("utf-8").strip()
    except UnicodeDecodeError:
        return data.decode("latin-1", errors="replace").strip()


def _parse(filename: str, data: bytes, limits: dict | None = None) -> dict:
    """Parse one document in this process (the parse process's work).

    ``limits`` overrides the module's bounds (the parent passes its own, so
    the child applies the same values).
    """
    limits = limits or {}
    ext = os.path.splitext(filename or "")[1].lower()
    warnings: list[str] = []
    flattened: list[str] = []

    if ext in _DOCX_EXTS:
        _check_docx_size(
            data,
            limits.get("max_docx_xml_bytes", MAX_DOCX_XML_BYTES),
            limits.get("max_docx_unpacked_bytes", MAX_DOCX_UNPACKED_BYTES),
        )
        text, flattened = _extract_docx(data)
        source_format = "docx"
    elif ext in _PDF_EXTS:
        text = _extract_pdf(data, limits.get("max_pages", MAX_PDF_PAGES))
        source_format = "pdf"
    elif ext in _TEXT_EXTS:
        text = _extract_text(data)
        source_format = "text"
    else:
        raise _unsupported_type()

    if not text:
        warnings.append("Das Dokument enthielt keinen extrahierbaren Text.")
    notices = _flattened_notices(flattened)
    warnings.extend(notice["message"] for notice in notices)

    return {
        "text": text,
        "source_format": source_format,
        "warnings": warnings,
        "flattened": notices,
    }


def _flattened_notices(codes: list[str]) -> list[dict]:
    """``{code, message}`` per kind of Word content whose form was simplified;
    the frontend shows the text of the code in the reader's language."""
    from services.docx_markdown import FLATTENED_MESSAGES

    return [
        {"code": code, "message": FLATTENED_MESSAGES[code]}
        for code in codes
        if code in FLATTENED_MESSAGES
    ]


def _unsupported_type() -> UnsupportedDocumentError:
    return UnsupportedDocumentError(
        code="unsupported_type",
        message=(
            "Nicht unterstütztes Dateiformat. Unterstützt werden Word "
            "(.docx), text-basierte PDFs und Textdateien (.txt, .md). "
            "Bild-PDFs (Scans) werden nicht unterstützt."
        ),
    )


def extract_text(filename: str, data: bytes) -> dict:
    """Extract plain text / Markdown from an uploaded document.

    Returns ``{"text": str, "source_format": "docx"|"pdf"|"text", "warnings":
    [..], "flattened": [{"code", "message"}, ..]}``; ``flattened`` names the
    Word content whose formatting Markdown could not keep (its messages are
    also in ``warnings``). Raises :class:`DocumentTooLargeError` (a ``ValueError``) when the
    document exceeds :data:`MAX_EXTRACT_BYTES`, :class:`UnsupportedDocumentError`
    for an unsupported type, a PDF with no text layer, a PDF over
    :data:`MAX_PDF_PAGES`, or a document too large to parse within the parse
    process's limits, and :class:`ExtractionBusyError` when no parse slot came
    free. Word and PDF files are parsed in a separate process (see the module
    docstring); plain text is decoded here.
    """
    if len(data) > MAX_EXTRACT_BYTES:
        raise DocumentTooLargeError()

    ext = os.path.splitext(filename or "")[1].lower()
    if ext in _TEXT_EXTS:
        return _parse(filename, data)
    if ext not in _DOCX_EXTS and ext not in _PDF_EXTS:
        raise _unsupported_type()
    return _parse_in_child(filename, data)


def _parse_in_child(filename: str, data: bytes) -> dict:
    """Run :func:`_parse` in a fresh interpreter under the parse limits."""
    if not _parse_slots.acquire(timeout=PARSE_SLOT_WAIT_SECONDS):
        raise ExtractionBusyError()
    try:
        header = {
            "filename": filename,
            "memory_limit_bytes": PARSE_MEMORY_LIMIT_BYTES,
            "cpu_seconds": PARSE_TIMEOUT_SECONDS,
            "limits": {
                "max_pages": MAX_PDF_PAGES,
                "max_docx_xml_bytes": MAX_DOCX_XML_BYTES,
                "max_docx_unpacked_bytes": MAX_DOCX_UNPACKED_BYTES,
            },
        }
        proc = subprocess.Popen(
            [sys.executable, "-m", "services.text_extraction"],
            cwd=_API_ROOT,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            out, err = proc.communicate(
                json.dumps(header).encode() + b"\n" + data,
                timeout=PARSE_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            logger.warning(
                "Text extraction of %s stopped after %s s",
                filename,
                PARSE_TIMEOUT_SECONDS,
            )
            raise _too_complex()
    finally:
        _parse_slots.release()

    try:
        payload = json.loads(out.decode("utf-8"))
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        stderr = err.decode("utf-8", "replace")[-2000:]
        # Killed by a signal (the CPU limit, or the kernel's OOM killer, which
        # picks this process first) or out of memory before it could answer.
        if proc.returncode < 0 or "MemoryError" in stderr:
            logger.warning(
                "Text extraction of %s ran out of its limits (exit %s)",
                filename,
                proc.returncode,
            )
            raise _too_complex()
        raise RuntimeError(
            f"Text extraction process failed (exit {proc.returncode}): {stderr}"
        )
    if "result" in payload:
        return payload["result"]
    error = payload.get("error") or {}
    if error.get("kind") == "unsupported":
        raise UnsupportedDocumentError(
            code=error["code"], message=error["message"], params=error.get("params")
        )
    if error.get("kind") == "memory":
        logger.warning("Text extraction of %s ran out of memory", filename)
        raise _too_complex()
    raise RuntimeError(
        f"Text extraction failed: {error.get('type')}: {error.get('message')}"
    )


def _limit_this_process(memory_bytes: int, cpu_seconds: int) -> None:
    """Cap the parse process's own memory and CPU time, and offer it first to
    the kernel's OOM killer so a squeeze in the container never takes the
    API worker instead."""
    import resource

    for limit, value in (
        (resource.RLIMIT_AS, memory_bytes),
        (resource.RLIMIT_CPU, cpu_seconds),
        # A process stopped by the CPU limit leaves no core file behind.
        (resource.RLIMIT_CORE, 0),
    ):
        try:
            resource.setrlimit(limit, (value, value))
        except (ValueError, OSError):
            # Not enforceable on this platform (macOS for RLIMIT_AS).
            pass
    try:
        with open("/proc/self/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass


def _child_main() -> int:
    """Entry of the parse process: a JSON header line, then the document's
    bytes on stdin; one JSON object on stdout."""
    stdin = sys.stdin.buffer
    result_out = sys.stdout.buffer
    # Whatever a parser prints goes to stderr, never into the result.
    sys.stdout = sys.stderr
    header = json.loads(stdin.readline())
    _limit_this_process(header["memory_limit_bytes"], header["cpu_seconds"])
    data = stdin.read()
    try:
        payload = {"result": _parse(header["filename"], data, header.get("limits"))}
    except UnsupportedDocumentError as exc:
        payload = {
            "error": {
                "kind": "unsupported",
                "code": exc.code,
                "message": exc.message,
                "params": exc.params,
            }
        }
    except MemoryError:
        payload = {"error": {"kind": "memory"}}
    except Exception as exc:  # reported to the parent, which logs it
        import traceback

        traceback.print_exc()
        payload = {
            "error": {
                "kind": "failed",
                "type": type(exc).__name__,
                "message": str(exc)[:500],
            }
        }
    del data
    result_out.write(json.dumps(payload, ensure_ascii=False).encode("utf-8"))
    result_out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(_child_main())
