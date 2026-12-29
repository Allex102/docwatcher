from pydantic import Field

from docwatcher.dto.search import Source as SourceData


class Source(SourceData):
    """Метаданные источника информации."""

    download_url: str = Field(
        description="Относительный URL для скачивания версии документа",
    )
