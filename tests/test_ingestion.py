from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import pytest
from pydantic import ValidationError
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from docwatcher.config import Settings
from docwatcher.ingestion.text import ExtractionError, Page, extract, split_pages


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
