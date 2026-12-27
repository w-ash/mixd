"""Unit tests for ConnectorPlaylistProcessingService.

The regression that matters: a source track that can't be resolved to a
canonical track becomes a first-class UNRESOLVED entry instead of being
silently dropped — so the imported playlist keeps its full count and order.
"""

from unittest.mock import AsyncMock, MagicMock, patch

from src.application.services.connector_playlist_processing_service import (
    ConnectorPlaylistProcessingService,
)
from src.domain.entities.track import (
    ConnectorArtistCredit,
    ConnectorTrack,
    Track,
)
from tests.fixtures import (
    make_connector_playlist,
    make_connector_playlist_item,
    make_mock_uow,
    make_track,
)

_PROCESS = (
    "src.application.use_cases._shared.connector_resolver"
    ".resolve_track_conversion_connector"
)


def _service(ingested: list[Track]) -> ConnectorPlaylistProcessingService:
    """The processing service over a resolution service that answers ``ingested``."""
    resolution = MagicMock()
    resolution.ingest_isolating = AsyncMock(return_value=(ingested, []))
    return ConnectorPlaylistProcessingService(resolution=resolution)


def _fake_connector() -> MagicMock:
    """A connector whose convert_track_to_connector echoes the source dict."""
    conn = MagicMock()

    def convert(data: dict) -> ConnectorTrack:
        return ConnectorTrack(
            connector_name="spotify",
            connector_track_identifier=data["id"],
            title=data.get("name") or "Untitled",
            artists=[
                ConnectorArtistCredit(credited_name=a["name"])
                for a in data.get("artists", [])
            ],
            album_identifier=None,
        )

    conn.convert_track_to_connector.side_effect = convert
    return conn


def _item(identifier: str, position: int, name: str, artist: str):
    return make_connector_playlist_item(
        identifier,
        position,
        extras={
            "track_name": name,
            "artist_names": [artist],
            "full_track_data": {
                "id": identifier,
                "name": name,
                "artists": [{"name": artist}],
            },
        },
    )


class TestUnresolvedEmission:
    async def test_unmatched_track_becomes_unresolved_entry_not_dropped(self):
        cp = make_connector_playlist(
            items=[
                _item("a", 0, "Track A", "Artist A"),
                _item("b", 1, "Track B", "Artist B"),
                _item("c", 2, "Ghost", "Nobody"),
            ]
        )
        # Ingest resolves only a and b; c is left unmatched (e.g. a local file
        # that produced no canonical track).
        service = _service([
            make_track(title="Track A", connector_track_identifiers={"spotify": "a"}),
            make_track(title="Track B", connector_track_identifiers={"spotify": "b"}),
        ])
        uow = make_mock_uow()

        with patch(_PROCESS, return_value=_fake_connector()):
            result = await service.process_connector_playlist(
                cp, uow, user_id="default"
            )

        # Every source position is preserved, in order — never dropped.
        assert len(result.entries) == 3
        assert result.metadata["unresolved_count"] == 1
        assert result.unresolved_count == 1

        # The unmatched position is unresolved, with display data carried.
        ghost = result.entries[2]
        assert ghost.is_resolved is False
        assert ghost.display_title == "Ghost"
        assert ghost.connector_track_ref is not None
        assert ghost.connector_track_ref.connector_track_identifier == "c"
        assert ghost.connector_track_ref.artists == ("Nobody",)

        # Resolved-only view excludes the hole.
        assert len(result.tracks) == 2

    async def test_an_entry_without_a_payload_keeps_its_place(self):
        """It is looked up, but there is nothing to store a new song from."""
        cp = make_connector_playlist(
            items=[
                make_connector_playlist_item(
                    identifier, position, extras={"track_name": identifier}
                )
                for position, identifier in enumerate(["own file", "known"])
            ]
        )
        known = make_track(title="Known")
        uow = make_mock_uow()
        uow.get_connector_repository().find_tracks_by_connectors = AsyncMock(
            return_value={("spotify", "known"): known}
        )
        service = _service([])
        connector = _fake_connector()

        with patch(_PROCESS, return_value=connector):
            result = await service.process_connector_playlist(cp, uow, user_id="u")

        assert [entry.display_title for entry in result.entries] == [
            "own file",
            "Known",
        ]
        connector.convert_track_to_connector.assert_not_called()
        service.resolution.ingest_isolating.assert_not_awaited()
