"""SEC-12: MIME sniffing, size and page limits, parse failures."""

from __future__ import annotations

import io
import zipfile

import pytest

from app.quill.parsing import (
    DOCX,
    MARKDOWN,
    MAX_BYTES,
    PDF,
    PLAIN,
    ParseFailed,
    UploadRejected,
    parse,
    parse_sync,
    sniff_mime,
)


def test_sniffs_pdf_and_text_types() -> None:
    assert sniff_mime(b"%PDF-1.7 ...", "x.bin") == PDF
    assert sniff_mime(b"# Title\nbody", "notes.md") == MARKDOWN
    assert sniff_mime(b"hello", "notes.txt") == PLAIN


def test_client_supplied_extension_is_not_trusted() -> None:
    with pytest.raises(UploadRejected):
        sniff_mime(b"\x7fELF\x00\x00binary", "report.pdf")
    with pytest.raises(UploadRejected):
        sniff_mime(b"plain text", "image.png")


def test_rejects_empty_oversized_and_non_utf8() -> None:
    with pytest.raises(UploadRejected):
        sniff_mime(b"", "a.txt")
    with pytest.raises(UploadRejected):
        sniff_mime(b"a" * (MAX_BYTES + 1), "a.txt")
    with pytest.raises(UploadRejected):
        sniff_mime("héllo".encode("latin-1"), "a.txt")


def test_zip_without_word_document_is_rejected() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("hello.txt", "x")
    with pytest.raises(UploadRejected):
        sniff_mime(buf.getvalue(), "file.docx")
    with pytest.raises(UploadRejected):
        sniff_mime(b"PK\x03\x04garbage", "file.docx")


def test_docx_is_detected() -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("word/document.xml", "<w:document/>")
    assert sniff_mime(buf.getvalue(), "x") == DOCX


def test_malformed_pdf_fails_parsing() -> None:
    with pytest.raises(ParseFailed):
        parse_sync(b"%PDF-1.4 this is not really a pdf", PDF)


def test_markdown_sections_follow_headings() -> None:
    parsed = parse_sync(b"# A\none\n\n## B\ntwo\n```\n# not a heading\n```\n", MARKDOWN)
    assert [s.heading for s in parsed.sections] == ["A", "B"]
    assert "# not a heading" in parsed.sections[1].text


async def test_parse_times_out() -> None:
    with pytest.raises(ParseFailed, match="longer than"):
        await parse(b"x " * 10, PLAIN, timeout_s=0.0)
