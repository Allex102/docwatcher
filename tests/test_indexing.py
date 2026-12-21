import json
import math

import httpx
import pytest

from docwatcher.indexing.embeddings import TEI, Embeddings, normalize
from docwatcher.indexing.qdrant import Qdrant


async def test_batch_cache_prefix_and_revision() -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["normalize"] and body["truncate"]
        requests.append(body["inputs"])
        return httpx.Response(200, json=[[3, 4] + [0] * 382 for _ in body["inputs"]])

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as client:
        provider = TEI(client, "model", "v1")
        embed = Embeddings(provider, 2)
        vectors = await embed.encode(["один", "два", "один", "три"])
        assert len(vectors) == 4 and vectors[0][:2] == [0.6, 0.8]
        assert await embed.encode(["один"]) == [vectors[0]]
        await embed.encode(["один"], query=True)
        provider.version = "model@v2"
        await embed.encode(["один"])
    assert requests == [
        ["passage: один", "passage: два"],
        ["passage: три"],
        ["query: один"],
        ["passage: один"],
    ]


@pytest.mark.parametrize("bad", [[1.0] * 383, [0.0] * 384, [math.nan] * 384, [math.inf] * 384])
def test_bad_embeddings(bad: list[float]) -> None:
    with pytest.raises(ValueError):
        normalize(bad)


async def test_provider_retries_and_checks_batch_count() -> None:
    statuses = iter([503, 200])

    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(next(statuses), json=[])

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(ValueError, match="count"):
            await Embeddings(TEI(client, "test", "v1"), 1).encode(["hello"])


async def test_incompatible_collection_is_not_recreated() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET"
        return httpx.Response(
            200,
            json={
                "result": {"config": {"params": {"vectors": {"size": 768, "distance": "Cosine"}}}}
            },
        )

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(ValueError, match="Incompatible"):
            await Qdrant(client, "test").ensure()
