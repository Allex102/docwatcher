"""Extract page text and split it into deterministic, overlapping character spans."""

from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import UUID, uuid5
from zipfile import ZipFile

from defusedxml.ElementTree import iterparse  # type: ignore[import-untyped]
from pypdf import PdfReader


class ExtractionError(Exception):
    """The original cannot be converted into usable text."""


@dataclass(frozen=True)
class Page:
    number: int | None
    text: str


@dataclass(frozen=True)
class Chunk:
    id: UUID
    index: int
    page: int | None
    start: int
    end: int
    content: str
    digest: str


def _docx_text(data: bytes) -> str:
    pieces: list[str] = []
    separators = {"p": "\n", "tab": "\t", "br": "\n", "cr": "\n"}
    with ZipFile(BytesIO(data)) as archive, archive.open("word/document.xml") as source:
        for _, element in iterparse(source, forbid_dtd=True):
            tag = element.tag.rsplit("}", 1)[-1]
            if tag == "t" and element.text:
                pieces.append(element.text)
            elif tag in separators:
                pieces.append(separators[tag])
            element.clear()
    return "".join(pieces)


def _pages(filename: str, data: bytes) -> Iterator[Page]:
    match Path(filename).suffix.lower():
        case ".pdf":
            reader = PdfReader(BytesIO(data))
            if reader.is_encrypted or len(reader.pages) > 5000:
                raise ExtractionError
            for number, page in enumerate(reader.pages, start=1):
                yield Page(number, page.extract_text())
        case ".docx":
            yield Page(None, _docx_text(data))
        case ".txt":
            yield Page(None, data.decode("utf-8-sig"))
        case _:
            raise ExtractionError


def extract(filename: str, data: bytes) -> list[Page]:
    pages = []
    total = 0
    try:
        for page in _pages(filename, data):
            text = page.text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
            total += len(text)
            if total > 20 * 1024 * 1024:
                raise ExtractionError
            if text.strip():
                pages.append(Page(page.number, text))
    except Exception as exc:
        # Parser errors can include document fragments; never publish them.
        raise ExtractionError from exc
    if not pages:
        raise ExtractionError
    return pages


def split_pages(version_id: UUID, pages: list[Page], size: int, overlap: int) -> list[Chunk]:
    chunks: list[Chunk] = []
    for page in pages:
        for start in range(0, len(page.text), size - overlap):
            end = min(start + size, len(page.text))
            content = page.text[start:end]
            if content.strip():
                if len(chunks) >= 30000:
                    raise ExtractionError
                digest = sha256(content.encode()).hexdigest()
                identity = uuid5(version_id, f"{page.number}:{start}:{end}:{digest}")
                chunks.append(
                    Chunk(identity, len(chunks), page.number, start, end, content, digest)
                )
            if end == len(page.text):
                break
    if not chunks:
        raise ExtractionError
    return chunks
