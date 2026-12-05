"""Upload validation and document parsing (spec sections 7 and 17, SEC-12).

- MIME is sniffed from the bytes, never trusted from the client: PDF (`%PDF-`), DOCX (a zip with
  `word/document.xml`), otherwise UTF-8 text with a `.md` / `.markdown` / `.txt` name.
- Size ≤ 20 MB, pages ≤ 500, parse timeout 60 s (parsing runs in a worker thread).
- Output: sections with page numbers and headings, so chunks keep `page` and `section`.
"""

from __future__ import annotations

import asyncio
import io
import re
import zipfile
from dataclasses import dataclass

from app.common.errors import BadRequest

MAX_BYTES = 20 * 1024 * 1024
MAX_PAGES = 500
PARSE_TIMEOUT_S = 60.0

PDF = "application/pdf"
DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
MARKDOWN = "text/markdown"
PLAIN = "text/plain"
ALLOWED = (PDF, DOCX, MARKDOWN, PLAIN)

_HEADING_MD = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")


class UploadRejected(BadRequest):
    code = "upload_rejected"


class ParseFailed(Exception):
    """Parsing failed after validation (stored as the document's `error`)."""


@dataclass(frozen=True)
class Section:
    text: str
    page: int | None
    heading: str | None


@dataclass(frozen=True)
class ParsedDocument:
    sections: list[Section]
    pages: int | None


def sniff_mime(data: bytes, filename: str) -> str:
    """The document type from its bytes. Raises UploadRejected for anything else."""
    if len(data) == 0:
        raise UploadRejected("The file is empty")
    if len(data) > MAX_BYTES:
        raise UploadRejected("The file is larger than 20 MB", {"max_bytes": MAX_BYTES})
    if data.startswith(b"%PDF-"):
        return PDF
    if data.startswith(b"PK\x03\x04"):
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as zf:
                if "word/document.xml" in zf.namelist():
                    return DOCX
        except zipfile.BadZipFile as exc:
            raise UploadRejected("The file is not a valid DOCX document") from exc
        raise UploadRejected("Only PDF, DOCX, Markdown and plain text files are supported")
    if b"\x00" in data[:8192]:
        raise UploadRejected("Binary files are not supported")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise UploadRejected("Text files must be UTF-8") from exc
    name = filename.lower()
    if name.endswith((".md", ".markdown")):
        return MARKDOWN
    if name.endswith(".txt") or "." not in name:
        return PLAIN
    raise UploadRejected("Only PDF, DOCX, Markdown and plain text files are supported")


def _parse_pdf(data: bytes) -> ParsedDocument:
    from pypdf import PdfReader
    from pypdf.errors import PdfReadError

    try:
        reader = PdfReader(io.BytesIO(data))
        pages = len(reader.pages)
    except (PdfReadError, ValueError, KeyError, OSError) as exc:
        raise ParseFailed(f"Could not read the PDF: {type(exc).__name__}") from exc
    if pages > MAX_PAGES:
        raise ParseFailed(f"The PDF has {pages} pages; the limit is {MAX_PAGES}")
    sections: list[Section] = []
    for number, page in enumerate(reader.pages, start=1):  # one page at a time (streaming)
        try:
            text = page.extract_text() or ""
        except Exception as exc:  # pypdf raises many types on malformed content streams
            raise ParseFailed(f"Could not read page {number} of the PDF") from exc
        text = text.strip()
        if text:
            sections.append(Section(text=text, page=number, heading=None))
    return ParsedDocument(sections=sections, pages=pages)


def _parse_docx(data: bytes) -> ParsedDocument:
    import docx

    try:
        document = docx.Document(io.BytesIO(data))
    except Exception as exc:
        raise ParseFailed(f"Could not read the DOCX: {type(exc).__name__}") from exc
    sections: list[Section] = []
    heading: str | None = None
    buffer: list[str] = []

    def flush() -> None:
        text = "\n".join(buffer).strip()
        if text:
            sections.append(Section(text=text, page=None, heading=heading))
        buffer.clear()

    for paragraph in document.paragraphs:
        style = (paragraph.style.name if paragraph.style is not None else "") or ""
        if style.lower().startswith(("heading", "title")) and paragraph.text.strip():
            flush()
            heading = paragraph.text.strip()
        elif paragraph.text.strip():
            buffer.append(paragraph.text)
    flush()
    return ParsedDocument(sections=sections, pages=None)


def _parse_markdown(text: str) -> ParsedDocument:
    sections: list[Section] = []
    heading: str | None = None
    buffer: list[str] = []
    in_code = False

    def flush() -> None:
        body = "\n".join(buffer).strip()
        if body:
            sections.append(Section(text=body, page=None, heading=heading))
        buffer.clear()

    for line in text.splitlines():
        if line.strip().startswith("```"):
            in_code = not in_code
        match = None if in_code else _HEADING_MD.match(line)
        if match:
            flush()
            heading = match.group(2).strip()
        else:
            buffer.append(line)
    flush()
    return ParsedDocument(sections=sections, pages=None)


def parse_sync(data: bytes, mime: str) -> ParsedDocument:
    if mime == PDF:
        return _parse_pdf(data)
    if mime == DOCX:
        return _parse_docx(data)
    text = data.decode("utf-8")
    if mime == MARKDOWN:
        return _parse_markdown(text)
    body = text.strip()
    return ParsedDocument(sections=[Section(text=body, page=None, heading=None)] if body else [], pages=None)


async def parse(data: bytes, mime: str, timeout_s: float = PARSE_TIMEOUT_S) -> ParsedDocument:
    """Parse in a worker thread with a timeout (SEC-12)."""
    try:
        return await asyncio.wait_for(asyncio.to_thread(parse_sync, data, mime), timeout_s)
    except TimeoutError as exc:
        raise ParseFailed(f"Parsing took longer than {int(timeout_s)} s") from exc
