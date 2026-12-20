from io import BytesIO
from uuid import uuid4
from zipfile import ZipFile

import pytest
from httpx import ASGITransport, AsyncClient

from docwatcher.config import Settings
from docwatcher.documents.files import MAX_BYTES, FileTooLarge, InvalidFile, inspect_file
from docwatcher.main import create_app


@pytest.mark.parametrize(
    ("name", "content"),
    [
        ("a.pdf", b"txt"),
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
        inspect_file("a.txt", BytesIO(b"x" * (MAX_BYTES + 1)))


def test_supported_files() -> None:
    stream = BytesIO()
    with ZipFile(stream, "w") as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", "<document/>")
    for name, file in [
        ("пример.docx", stream),
        ("a.PDF", BytesIO(b"%PDF-1.6")),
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
