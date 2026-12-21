from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import pytest
from httpx import ASGITransport, AsyncClient

from docwatcher.config import Settings
from docwatcher.documents.enums import ValidationSize
from docwatcher.documents.validation import inspect_file
from docwatcher.exceptions import FileTooLarge, InvalidFile
from docwatcher.main import create_app


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.pdf", b"txt"),
        ("truncated.pdf", b"%PDF-1.6"),
        ("a.pdf", b"%PDF-1.6\nstartxref\n9999\n%%EOF"),
        ("a.txt", b"end\xc3"),
        ("a.txt", b""),
        ("a.txt", b"\xff"),
        ("a.txt", b"x\0"),
        ("a.docx", b"PK"),
        ("../a.txt", b"test"),
        ("a.exe", b"test"),
    ],
)
def test_bad_files(name: str, content: bytes) -> None:
    with pytest.raises(InvalidFile):
        inspect_file(name, BytesIO(content))


def test_file_limit() -> None:
    with pytest.raises(FileTooLarge):
        inspect_file("a.txt", BytesIO(b"x" * (ValidationSize.MAX_BYTES + 1)))


def test_supported_files() -> None:
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
    for name, file in [
        ("пример.docx", stream),
        ("a.PDF", BytesIO(b"%PDF-1.6\nxref\n0 0\ntrailer\n<<>>\nstartxref\n9\n%%EOF")),
        ("a.txt", BytesIO("Текст".encode())),
    ]:
        info = inspect_file(name, file)
        assert info.name == name and info.size == len(file.getvalue())
        assert file.tell() == 0


async def test_production_denies_dev_headers() -> None:
    app = create_app(Settings(_env_file="env.example", app_env="production"))
    async with (
        app.router.lifespan_context(app),
        AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client,
    ):
        response = await client.get(
            "/api/v1/documents", headers={"X-User-ID": str(uuid4()), "X-Tenant-ID": str(uuid4())}
        )
        assert response.status_code == 403


@pytest.mark.parametrize("xml", ["<document>", "<other/>", "<!DOCTYPE document><document/>"])
def test_bad_docx_xml(xml: str) -> None:
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", xml)
    with pytest.raises(InvalidFile):
        inspect_file("a.docx", stream)


def test_utf8_crosses_buffer_boundary_at_size_limit() -> None:
    data = b"x" * (256 * 1024 - 1) + "я".encode()
    assert (
        inspect_file("файл.txt", BytesIO(data.ljust(ValidationSize.MAX_BYTES))).size
        == ValidationSize.MAX_BYTES
    )


async def test_multipart_limit_before_upload() -> None:
    async with AsyncClient(
        transport=ASGITransport(app=create_app()), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/v1/documents",
            files={"file": ("big.txt", b"x" * (ValidationSize.MAX_BYTES + 1024 * 1024))},
        )
        assert response.status_code == 413
        assert response.json()["request_id"] == response.headers["X-Request-ID"]
