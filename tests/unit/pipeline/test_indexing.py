import json
import math
from uuid import uuid4

import httpx
import pytest

from docwatcher.indexing.embeddings import Embeddings, normalize
from docwatcher.infrastructure.qdrant import Qdrant
from docwatcher.infrastructure.tei import TEI


async def test_batch_cache_prefix_and_revision() -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        assert body["normalize"] and not body["truncate"]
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


@pytest.mark.parametrize("operation", ["count", "scroll", "delete"])
@pytest.mark.parametrize("exists", [True, False, None], ids=["present", "missing", "unknown"])
async def test_404_requires_confirmation_of_missing_collection(
    operation: str, exists: bool | None
) -> None:
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request.url.path)
        if request.url.path.endswith("/exists"):
            if exists is None:
                return httpx.Response(503)
            return httpx.Response(200, json={"result": {"exists": exists}})
        return httpx.Response(404)

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as client:
        store = Qdrant(client, "test")

        async def run() -> None:
            if operation == "count":
                assert await store.count(uuid4(), uuid4()) == 0
            elif operation == "scroll":
                assert [page async for page in store.pages("bucket")] == []
            else:
                await store.delete({"must": []})

        if exists is False:
            await run()
        else:
            with pytest.raises(httpx.HTTPStatusError) as error:
                await run()
            assert error.value.response.status_code == (503 if exists is None else 404)
    assert requests == [f"/collections/test/points/{operation}", "/collections/test/exists"]


@pytest.mark.parametrize("count", [False, -1, 2.5, "0"])
async def test_invalid_point_count_is_not_treated_as_index_loss(count: object) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"result": {"count": count}})

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(ValueError, match="point count"):
            await Qdrant(client, "test").count(uuid4(), uuid4())


async def test_cache_eviction_and_copy() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=[[1.0] + [0.0] * 383])

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as client:
        embed = Embeddings(TEI(client, "test", "v1"), 1, cache_limit=2)
        first = await embed.encode(["a", "b"])
        first[0][0] = 0
        assert (await embed.encode(["a"]))[0][0] == 1
        await embed.encode(["c"])
        await embed.encode(["b"])
        assert (embed.hits, embed.misses, len(embed.cache)) == (1, 4, 2)


async def test_long_input_preserves_suffix_and_prefix() -> None:
    completed = []

    def respond(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["inputs"]
        assert not json.loads(request.content)["truncate"]
        if any(len(part) > 15 for part in inputs):
            return httpx.Response(413, text="too many tokens")
        completed.extend(inputs)
        return httpx.Response(
            200,
            json=[
                [1, 0] + [0] * 382 if "начало" in part else [0, 1] + [0] * 382 for part in inputs
            ],
        )

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as client:
        vectors = await Embeddings(TEI(client, "test", "v1"), 2).encode(["начало конец", "я"])
        assert completed == ["passage: начало", "passage:  конец", "passage: я"]
        assert vectors[0][:2] == pytest.approx([math.sqrt(0.5)] * 2)
        assert vectors[1][:2] == [0, 1]


@pytest.mark.parametrize(
    "field", ["model_id", "model_sha", "max_input_length", "pooling", "dimension"]
)
async def test_live_model_contract(field: str) -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/info":
            return httpx.Response(
                200,
                json={
                    "model_id": "wrong" if field == "model_id" else "test",
                    "model_sha": "wrong" if field == "model_sha" else "v1",
                    "model_type": {
                        "embedding": {"pooling": "cls" if field == "pooling" else "mean"}
                    },
                    "max_input_length": 256 if field == "max_input_length" else 512,
                },
            )
        assert field == "dimension"
        return httpx.Response(200, json=[[1.0] * 768])

    async with httpx.AsyncClient(
        base_url="http://test", transport=httpx.MockTransport(respond)
    ) as client:
        with pytest.raises(ValueError):
            await TEI(client, "test", "v1").verify(probe=True)


@pytest.mark.parametrize(
    ("status", "code"),
    [
        (401, "indexing_configuration"),
        (403, "indexing_configuration"),
        (400, "indexing_failed"),
        (429, "indexing_unavailable"),
        (503, "indexing_unavailable"),
    ],
)
def test_failure_classification(status: int, code: str) -> None:
    from docwatcher.indexing.worker import failure_code

    response = httpx.Response(status, request=httpx.Request("GET", "http://test"))
    with pytest.raises(httpx.HTTPStatusError) as error:
        response.raise_for_status()
    assert failure_code(error.value) == code
