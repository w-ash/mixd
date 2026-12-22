"""Pydantic schemas for album endpoints."""

from src.interface.api.schemas.common import EnrichmentRequest


class EnrichAlbumsRequest(EnrichmentRequest):
    """Body for ``POST /albums/enrich``."""
