from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import pytest
from pydantic import ValidationError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from docwatcher.config import Settings
from docwatcher.dto import Page
from docwatcher.exceptions import ExtractionError
from docwatcher.ingestion.text import extract, split_pages


def test_docx_preserves_paragraphs_and_tabs() -> None:
    data = BytesIO()
    with ZipFile(data, "w") as archive:
        archive.writestr(
            "word/document.xml",
            '<w:document xmlns:w="urn:word"><w:body>'
            "<w:p><w:r><w:t>Один</w:t><w:tab/><w:t>два</w:t></w:r></w:p>"
            "<w:p><w:r><w:t>Три</w:t></w:r></w:p></w:body></w:document>",
        )
    assert extract("test.docx", data.getvalue()) == [Page(None, "Один\tдва\nТри\n")]


def test_pdf_page_numbers_include_blank_pages() -> None:
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    page = writer.add_blank_page(200, 200)
    font = DictionaryObject(
        {
            NameObject("/Type"): NameObject("/Font"),
            NameObject("/Subtype"): NameObject("/Type1"),
            NameObject("/BaseFont"): NameObject("/Helvetica"),
        }
    )
    page[NameObject("/Resources")] = DictionaryObject(
        {NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})}
    )
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 12 Tf 10 100 Td (Phase three) Tj ET")
    page[NameObject("/Contents")] = stream
    data = BytesIO()
    writer.write(data)
    assert extract("a.PDF", data.getvalue()) == [Page(2, "Phase three")]


@pytest.mark.parametrize(
    ("name", "data"),
    [("a.pdf", b"broken"), ("b.docx", b"bad"), ("a.txt", b"\n "), ("a.txt", b"\xff")],
)
def test_unreadable_document(name: str, data: bytes) -> None:
    with pytest.raises(ExtractionError):
        extract(name, data)


def test_deterministic_chunks_and_offsets() -> None:
    pages = extract("a.txt", "АБВГДЕ\r\nЖ".encode("utf-8-sig"))
    assert pages == [Page(None, "АБВГДЕ\nЖ")]
    version_id = uuid4()
    chunks = split_pages(version_id, pages, 5, 2)
    assert chunks == split_pages(version_id, pages, 5, 2)
    assert chunks[0].id != split_pages(uuid4(), pages, 5, 2)[0].id
    assert [(c.start, c.end, c.content) for c in chunks] == [(0, 5, "АБВГД"), (3, 8, "ГДЕ\nЖ")]
    assert [c.page for c in split_pages(version_id, [Page(1, "a"), Page(3, "b")], 5, 2)] == [1, 3]


def test_invalid_overlap() -> None:
    with pytest.raises(ValidationError, match="CHUNK_OVERLAP"):
        Settings(_env_file="env.example", chunk_size=10, chunk_overlap=10)


@pytest.mark.parametrize("count", [5000, 5001])
def test_pdf_page_limit(count: int, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace
    from unittest.mock import Mock

    page = Mock()
    page.extract_text.return_value = "hello"
    reader = SimpleNamespace(is_encrypted=False, pages=[page] * count)
    monkeypatch.setattr("docwatcher.ingestion.text.PdfReader", lambda _: reader)
    if count == 5000:
        assert len(extract("sample.pdf", b"pdf")) == 5000
    else:
        with pytest.raises(ExtractionError):
            extract("sample.pdf", b"pdf")
        page.extract_text.assert_not_called()


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (10, 10), (10, -1), (10, 11)])
def test_invalid_split_parameters(size: int, overlap: int) -> None:
    with pytest.raises(ValueError):
        split_pages(uuid4(), [Page(None, "abc")], size, overlap)


@pytest.mark.parametrize("fraction", [0.0, 0.5, 1.0])
def test_retry_delay(fraction: float, monkeypatch: pytest.MonkeyPatch) -> None:
    from docwatcher.ingestion.pipeline import retry_delay

    monkeypatch.setattr("docwatcher.ingestion.pipeline.uniform", lambda low, high: high * fraction)
    for attempt in (1, 2, 6):
        assert retry_delay(attempt).total_seconds() == min(60, 2**attempt * (1 + 0.2 * fraction))


async def test_parser_cancelled(monkeypatch: pytest.MonkeyPatch) -> None:
    import asyncio

    from docwatcher.ingestion.parser import parse

    child = None
    spawn = asyncio.create_subprocess_exec

    async def capture(*args, **kwargs):
        nonlocal child
        child = await spawn(*args, **kwargs)
        return child

    async def pause() -> bool:
        raise asyncio.CancelledError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", capture)
    with pytest.raises(asyncio.CancelledError):
        await parse(b"ok", ".txt", uuid4(), Settings(_env_file="env.example"), pause)
    assert child is not None and child.returncode is not None
