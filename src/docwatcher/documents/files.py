from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO
from zipfile import BadZipFile, ZipFile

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
    match Path(name).suffix.lower():
        case ".pdf":
            if stream.read(5) != b"%PDF-":
                raise InvalidFile
        case ".docx":
            try:
                with ZipFile(stream) as archive:
                    for part in ("[Content_Types].xml", "word/document.xml"):
                        if not archive.getinfo(part).file_size:
                            raise InvalidFile
            except (BadZipFile, KeyError, UnicodeError) as exc:
                raise InvalidFile from exc
        case ".txt":
            try:
                for line in stream:
                    if b"\0" in line:
                        raise InvalidFile
                    line.decode("utf-8")
            except UnicodeError as exc:
                raise InvalidFile from exc
        case _:
            raise InvalidFile
    stream.seek(0)
    digest = sha256()
    while chunk := stream.read(1024 * 256):
        digest.update(chunk)
    stream.seek(0)
    return FileInfo(name, size, digest.hexdigest())
