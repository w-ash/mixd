"""Shared Pydantic v2 schemas for API responses.

Provides the standard response envelopes used across all endpoints:
paginated lists and generic wrappers.
"""

from pydantic import BaseModel, ConfigDict, Field


class PaginatedResponse[T](BaseModel):
    """Generic paginated list response.

    Uses Python 3.12+ generic syntax for type-safe pagination
    across all list endpoints.
    """

    model_config = ConfigDict(from_attributes=True)

    data: list[T]
    total: int | None = None
    limit: int
    offset: int
    next_cursor: str | None = None


class EnrichmentRequest(BaseModel):
    """Which entities an enrichment run takes."""

    limit: int | None = Field(default=None, ge=1, le=10_000)
    refresh_older_than_days: int = Field(default=30, ge=0, le=3650)
