from collections.abc import Iterable

from pydantic import BaseModel


def present[T: BaseModel](schema: type[T], data: object) -> T:
    """Validate a use case result against the public field allowlist."""
    return schema.model_validate(data, from_attributes=True)


def present_list[T: BaseModel](schema: type[T], rows: Iterable[object]) -> list[T]:
    return [present(schema, row) for row in rows]
