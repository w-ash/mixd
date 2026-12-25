"""The count that a service caches on the sign-in, on its card."""

from unittest.mock import AsyncMock

import pytest

from src.infrastructure.connectors._shared.connector_status import get_connector_status
from src.infrastructure.connectors._shared.token_storage import StoredToken
from src.infrastructure.connectors.discovery import discover_connectors


@pytest.mark.parametrize(
    ("cached", "detail"),
    [
        ({"collection_count": 1204}, "1,204 releases"),
        # An empty collection is an invitation to start, not an error.
        ({"collection_count": 0}, "0 releases"),
        ({"collection_count": "many"}, None),
        ({}, None),
    ],
)
async def test_the_card_shows_the_cached_count(
    cached: dict[str, object], detail: str | None
) -> None:
    storage = AsyncMock()
    storage.load_token.return_value = StoredToken(access_token="t", extra_data=cached)

    status = await get_connector_status(
        "discogs", discover_connectors()["discogs"], "u1", storage
    )

    assert status.detail == detail
