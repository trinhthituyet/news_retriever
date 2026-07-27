"""Pydantic request/response models for the News Retriever API."""

from pydantic import BaseModel, Field


class CollectRequest(BaseModel):
    from_date: str | None = Field(
        default=None,
        description="ISO date to collect articles from. If omitted, the "
        "LAST_DAY_RETRIEVED value from config.txt is used.",
    )


class CollectResponse(BaseModel):
    sources: int
    collected: int
    indexed: int
    failed: int
    from_date: str
    last_day_retrieved: str


class AskRequest(BaseModel):
    question: str = Field(..., description="Natural-language question about the news.")
    k: int = Field(default=5, ge=1, le=20, description="How many articles to retrieve as context.")
    days: int | None = Field(default=None, description="Only use articles from the last N days.")


class DigestRequest(BaseModel):
    days: int = Field(default=1, ge=1, le=30, description="Summarize articles from the last N days.")
