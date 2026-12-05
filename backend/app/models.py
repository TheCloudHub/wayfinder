"""Pydantic request/response schemas."""
from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)  # "   " is rejected

    # Bounded to keep prompt size / Bedrock token cost predictable.
    question: str = Field(..., min_length=1, max_length=2000, description="The user's question")
    top_k: int | None = Field(None, ge=1, le=20)


class Source(BaseModel):
    source: str
    category: str
    score: float


class ChatResponse(BaseModel):
    answer: str
    sources: list[Source]


class IngestUrlsRequest(BaseModel):
    urls: list[str] = Field(..., min_length=1, max_length=20)
    category: str = Field("web", min_length=1, max_length=40, pattern=r"^[A-Za-z0-9_-]+$")


class IngestResponse(BaseModel):
    chunks: int
    files: int | None = None
    ingested: list[str] | None = None
    errors: list[dict] | None = None
    message: str | None = None
