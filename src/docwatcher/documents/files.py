import codecs
import re
import zlib
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO
from xml.parsers import expat
from zipfile import ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile

from docwatcher.exceptions.base import AppError

MAX_BYTES = 20 * 1024 * 1024


class InvalidFile(AppError):
    status_code = 422
    code = "invalid_file"
    detail = "Expected a non-empty PDF, DOCX or UTF-8 TXT file"


class FileTooLarge(AppError):
    status_code = 413
    code = "file_too_large"
    detail = "Maximum file size is 20 MiB"


@dataclass(frozen=True)
class FileInfo:
    name: str
    size: int
    digest: str


def _check_pdf(stream: BinaryIO, size: int) -> None:
    if not re.match(rb"%PDF-(1\.[0-7]|2\.0)", stream.read(8)):
        raise InvalidFile
    stream.seek(max(0, size - 1024))
    trailer = re.search(rb"startxref\s+(\d{1,20})\s+%%EOF\s*$", stream.read())
    if not trailer or not 0 < int(trailer[1]) < size:
        raise InvalidFile
    stream.seek(int(trailer[1]))
    # Cross-reference table or a PDF 1.5+ cross-reference stream.
    if not re.match(rb"(xref\s|\d+\s+\d+\s+obj\s)", stream.read(64)):
        raise InvalidFile


def _check_xml(archive: ZipFile, path: str, root: str) -> None:
    parser = expat.ParserCreate(namespace_separator="}")

    def check_root(name: str, attributes: dict[str, str]) -> None:
        if name.split("}")[-1] != root:
            raise InvalidFile
        parser.StartElementHandler = None

    def reject_doctype(*args: object) -> None:
        raise InvalidFile

    parser.StartElementHandler = check_root
    parser.StartDoctypeDeclHandler = reject_doctype
    with archive.open(path) as xml:
        parser.ParseFile(xml)


def _check_docx(stream: BinaryIO) -> None:
    try:
        with ZipFile(stream) as archive:
            parts = archive.infolist()
            if len(parts) > 4096 or sum(item.file_size for item in parts) > 64 * 1024 * 1024:
                raise InvalidFile
            if len(set(archive.namelist())) != len(parts) or any(
                item.flag_bits & 1 or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)
                for item in parts
            ):
                raise InvalidFile
            _check_xml(archive, "[Content_Types].xml", "Types")
            _check_xml(archive, "word/document.xml", "document")
    except (
        BadZipFile,
        expat.ExpatError,
        zlib.error,
        EOFError,
        LookupError,
        NotImplementedError,
        ValueError,
    ) as exc:
        raise InvalidFile from exc


def inspect_file(name: str, stream: BinaryIO) -> FileInfo:
    if not name.strip() or len(name) > 255 or any(c in "/\\" or not c.isprintable() for c in name):
        raise InvalidFile
    stream.seek(0, 2)
    size = stream.tell()
    if size > MAX_BYTES:
        raise FileTooLarge
    if not size:
        raise InvalidFile
    stream.seek(0)
    decoder = None
    match Path(name).suffix.lower():
        case ".pdf":
            _check_pdf(stream, size)
        case ".docx":
            _check_docx(stream)
        case ".txt":
            decoder = codecs.getincrementaldecoder("utf-8")()
        case _:
            raise InvalidFile
    stream.seek(0)
    digest = sha256()
    try:
        while chunk := stream.read(256 * 1024):
            digest.update(chunk)
            if decoder and "\0" in decoder.decode(chunk):
                raise InvalidFile
        if decoder:
            decoder.decode(b"", final=True)
    except UnicodeError as exc:
        raise InvalidFile from exc
    stream.seek(0)
    return FileInfo(name, size, digest.hexdigest())
