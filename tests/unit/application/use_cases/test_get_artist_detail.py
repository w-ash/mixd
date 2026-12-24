"""Unit tests for GetArtistDetailUseCase.

Covers assembly (mappings + counts + favorite), the external-URL builders, the
related-project extraction from connector payloads, and the not-found path.
"""

from uuid import uuid7

import pytest

from src.application.use_cases.get_artist_detail import (
    GetArtistDetailCommand,
    GetArtistDetailUseCase,
)
from src.domain.entities.artist import ConnectorArtist
from src.domain.exceptions import NotFoundError
from src.domain.repositories.connector_record import MappedRecord
from src.domain.repositories.track import LibraryTotals
from tests.fixtures import make_artist
from tests.fixtures.mocks import make_mock_uow


def _mapping(
    connector_name: str = "spotify",
    identifier: str = "4tZwfgrHOc3mvqYlEYSvVi",
    *,
    name: str = "Daft Punk",
    is_primary: bool = True,
    raw_metadata: dict | None = None,
) -> MappedRecord[ConnectorArtist]:
    return MappedRecord(
        match_method="mbid",
        confidence=95,
        is_primary=is_primary,
        record=ConnectorArtist(
            connector_name=connector_name,
            connector_artist_identifier=identifier,
            name=name,
            raw_metadata=raw_metadata or {},
        ),
    )


@pytest.fixture
def mock_uow():
    return make_mock_uow()


class TestGetArtistDetailUseCase:
    """Assembly, URL building and related projects."""

    async def test_assembles_detail(self, mock_uow) -> None:
        artist = make_artist("Daft Punk")
        mock_uow.get_artist_repository().get_artist_by_id.return_value = artist
        mock_uow.get_artist_repository().get_library_totals.return_value = (
            LibraryTotals({artist.id: 31}, {artist.id: 512})
        )
        mock_uow.get_artist_favorite_repository().get_favorite_status_batch.return_value = {
            artist.id
        }
        mock_uow.get_artist_connector_repository().get_full_mappings.return_value = {
            artist.id: [_mapping()]
        }

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=artist.id), mock_uow
        )

        assert result.artist.name == "Daft Punk"
        assert result.track_count == 31
        assert result.play_count == 512
        assert result.is_favorited is True
        assert len(result.connector_mappings) == 1
        assert result.connector_mappings[0].external_url == (
            "https://open.spotify.com/artist/4tZwfgrHOc3mvqYlEYSvVi"
        )

    async def test_related_projects_from_payloads(self, mock_uow) -> None:
        artist = make_artist("Caribou")
        mock_uow.get_artist_repository().get_artist_by_id.return_value = artist
        mock_uow.get_artist_connector_repository().get_full_mappings.return_value = {
            artist.id: [
                _mapping(
                    "musicbrainz",
                    "mbid-1",
                    name="Caribou",
                    raw_metadata={
                        "aliases": [{"name": "Manitoba"}],
                    },
                ),
                _mapping(
                    "discogs",
                    "55",
                    name="Caribou",
                    is_primary=False,
                    raw_metadata={
                        "aliases": ["Daphni"],
                        "members": [{"name": "Dan Snaith", "id": "99"}],
                    },
                ),
            ]
        }

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=artist.id), mock_uow
        )

        by_relation = {(r.name, r.relation) for r in result.related}
        assert ("Manitoba", "alias") in by_relation
        assert ("Daphni", "alias") in by_relation
        assert ("Dan Snaith", "member") in by_relation

    async def test_an_id_tells_two_members_with_one_name_apart(self, mock_uow) -> None:
        """And a member that two records state is listed once."""
        artist = make_artist("Caribou")
        mock_uow.get_artist_repository().get_artist_by_id.return_value = artist
        first, second = (
            {"members": [{"name": "John Smith", "id": member_id}]}
            for member_id in ("1", "2")
        )
        mock_uow.get_artist_connector_repository().get_full_mappings.return_value = {
            artist.id: [
                _mapping("discogs", identifier, name="Caribou", raw_metadata=raw)
                for identifier, raw in (("55", first), ("56", second), ("57", first))
            ]
        }

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=artist.id), mock_uow
        )

        assert [r.identifier for r in result.related] == ["1", "2"]

    async def test_malformed_payload_is_ignored(self, mock_uow) -> None:
        artist = make_artist("Broken")
        mock_uow.get_artist_repository().get_artist_by_id.return_value = artist
        mock_uow.get_artist_connector_repository().get_full_mappings.return_value = {
            artist.id: [
                _mapping(
                    "musicbrainz",
                    "mbid-2",
                    raw_metadata={"aliases": "not-a-list", "members": [{}, None]},
                )
            ]
        }

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=artist.id), mock_uow
        )

        assert result.related == []

    async def test_missing_artist_raises_not_found(self, mock_uow) -> None:
        mock_uow.get_artist_repository().get_artist_by_id.return_value = None

        with pytest.raises(NotFoundError):
            await GetArtistDetailUseCase().execute(
                GetArtistDetailCommand(user_id="test-user", artist_id=uuid7()), mock_uow
            )
