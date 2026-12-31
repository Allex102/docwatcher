from pydantic import BaseModel, ConfigDict, Field, FiniteFloat, NonNegativeInt, field_validator


class Claim(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)
    source: int = Field(ge=1)
    quote: str = Field(min_length=1, max_length=512)
    text: str = Field(min_length=1, max_length=2000)

    @field_validator("text")
    @classmethod
    def no_embedded_citations(cls, text: str) -> str:
        if any(c in text for c in "[]\x00"):
            raise ValueError("The server supplies citation markers")
        return text


class Completion(BaseModel):
    model_config = ConfigDict(extra="forbid")
    claims: list[Claim] = Field(max_length=8)
    has_conflict: bool = Field(strict=True)


class SentenceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ids: list[int] = Field(max_length=8)


class MultiDocumentSelection(SentenceSelection):
    has_conflict: bool


class EvidenceSelection(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    keep: list[int] = Field(min_length=2, max_length=8)


class Usage(BaseModel):
    prompt_tokens: NonNegativeInt | None = None
    completion_tokens: NonNegativeInt | None = None


class Timings(BaseModel):
    predicted_per_second: FiniteFloat | None = Field(default=None, ge=0)
