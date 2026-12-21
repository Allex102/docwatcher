"""One disposable parser per document. Only the extension and numeric options reach argv."""

import asyncio
import sys
from asyncio.subprocess import PIPE
from collections.abc import Awaitable, Callable
from uuid import UUID

from pydantic import TypeAdapter

from docwatcher.config import Settings
from docwatcher.dto import Chunk
from docwatcher.exceptions import ExtractionError
from docwatcher.ingestion.text import extract, split_pages

CHUNKS = TypeAdapter(list[Chunk])


def _main() -> None:
    suffix, version, size, overlap, memory = sys.argv[1:]
    if sys.platform.startswith("linux"):
        import resource

        limit = int(memory) * 1024 * 1024
        resource.setrlimit(resource.RLIMIT_AS, (limit, limit))
    pages = extract("document" + suffix, sys.stdin.buffer.read())
    print("chunking", flush=True)
    chunks = split_pages(UUID(version), pages, int(size), int(overlap))
    sys.stdout.buffer.write(CHUNKS.dump_json(chunks))


async def parse(
    data: bytes,
    suffix: str,
    version_id: UUID,
    settings: Settings,
    start_chunking: Callable[[], Awaitable[bool]],
) -> list[Chunk] | None:
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "docwatcher.ingestion.parser",
        suffix,
        str(version_id),
        str(settings.chunk_size),
        str(settings.chunk_overlap),
        str(settings.parser_memory_mb),
        stdin=PIPE,
        stdout=PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    assert child.stdin and child.stdout
    try:
        child.stdin.write(data)
        await child.stdin.drain()
        child.stdin.close()
        if await child.stdout.readline() != b"chunking\n":
            raise ExtractionError
        if not await start_chunking():
            return None
        payload = await child.stdout.read()
        if await child.wait():
            raise ExtractionError
        return CHUNKS.validate_json(payload)
    except (BrokenPipeError, ConnectionResetError) as exc:
        raise ExtractionError from exc
    finally:
        if child.returncode is None:
            try:
                child.kill()
            except ProcessLookupError:
                pass
            # Drain the pipe even when a timeout interrupts a large result.
            await child.stdout.read()
            await child.wait()


if __name__ == "__main__":
    try:
        _main()
    except (ExtractionError, MemoryError):
        sys.exit(1)
