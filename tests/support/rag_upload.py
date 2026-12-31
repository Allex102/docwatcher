"""Upload and remove real documents in an isolated evaluation tenant."""

import asyncio
from contextlib import AsyncExitStack
from uuid import UUID

import httpx


async def upload(api: httpx.AsyncClient, cleanup: AsyncExitStack, name: str, data: bytes) -> UUID:
    response = await api.post("/documents", files={"file": (name, data)})
    doc = UUID(response.raise_for_status().json()["document_id"])
    path = f"/documents/{doc}"

    async def remove() -> None:
        (await api.delete(path)).raise_for_status()

    cleanup.push_async_callback(remove)
    return doc


async def wait_indexed(api: httpx.AsyncClient, doc: UUID) -> None:
    path = f"/documents/{doc}"
    async with asyncio.timeout(150):
        while True:
            version = (await api.get(path)).raise_for_status().json()["versions"][0]
            assert version["status"] != "failed", version
            if version["status"] == "indexed":
                return
            await asyncio.sleep(0.5)
