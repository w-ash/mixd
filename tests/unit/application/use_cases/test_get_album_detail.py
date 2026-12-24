"""Unit tests for GetAlbumDetailUseCase: the assembly, the links, and not found."""

from uuid import uuid7

import pytest

from src.application.use_cases.get_album_detail import (
    GetAlbumDetailCommand,
    GetAlbumDetailUseCase,
)
from src.domain.entities.album import ConnectorAlbum
from src.domain.exceptions import NotFoundError
from src.domain.repositories.album import AlbumTrack
from src.domain.repositories.connector_record import MappedRecord
from tests.fixtures import (
    make_album,
    make_mock_uow,
    make_track,
    make_track_preference,
    make_track_tag,
)


def _edition(connector: str, identifier: str, **fields) -> MappedRecord[ConnectorAlbum]:
    return MappedRecord(
        match_method="direct_import",
        confidence=100,
        is_primary=True,
        record=ConnectorAlbum(
            connector_name=connector,
            connector_album_identifier=identifier,
            title="Swim (Deluxe)",
            artists=(),
            **fields,
        ),
    )


@pytest.fixture
def uow():
    return make_mock_uow()


async def _detail(uow, album):
    uow.get_album_repository().get_album_by_id.return_value = album
    return await GetAlbumDetailUseCase().execute(
        GetAlbumDetailCommand(user_id="u", album_id=album.id), uow
    )


async def test_each_track_carries_what_the_user_wrote_on_it(uow) -> None:
    album = make_album("Swim")
    odessa, sun = make_track(title="Odessa"), make_track(title="Sun")
    albums = uow.get_album_repository()
    albums.get_album_tracks.return_value = [
        AlbumTrack(odessa, 1, 1),
        AlbumTrack(sun, 1, 2),
    ]
    albums.get_cover_urls.return_value = {album.id: "https://img/640"}
    # A like on one service is enough.
    uow.get_like_repository().get_liked_status_batch.return_value = {sun.id: {"lastfm"}}
    uow.get_preference_repository().get_preferences.return_value = {
        odessa.id: make_track_preference(track_id=odessa.id, state="star")
    }
    uow.get_tag_repository().get_tags.return_value = {
        sun.id: [make_track_tag(track_id=sun.id, tag="mood:warm")]
    }

    result = await _detail(uow, album)

    assert [entry.track.title for entry in result.tracks] == ["Odessa", "Sun"]
    assert result.liked_track_ids == {sun.id}
    assert result.annotations.preferences == {odessa.id: "star"}
    assert result.annotations.tags == {sun.id: ["mood:warm"]}
    assert result.cover_url == "https://img/640"


@pytest.mark.parametrize(
    ("in_library", "shown"), [(["Odessa"], ["Odessa"]), ([], ["Outside"])]
)
async def test_tracks_outside_the_library_show_only_on_an_album_with_no_library_track(
    uow, in_library, shown
) -> None:
    outside = make_track(title="Outside")
    by_scope = {
        "in": [make_track(title=title) for title in in_library],
        "out": [outside],
    }
    uow.get_album_repository().get_album_tracks.side_effect = (
        lambda _album_id, *, user_id, library="in": [
            AlbumTrack(track, 1, 1) for track in by_scope[library]
        ]
    )

    result = await _detail(uow, make_album("Swim"))

    assert [entry.track.title for entry in result.tracks] == shown
    assert result.outside_library_ids == (set() if in_library else {outside.id})


@pytest.mark.parametrize(
    ("edition", "url"),
    [
        (_edition("spotify", "al-1"), "https://open.spotify.com/album/al-1"),
        (_edition("apple", "77"), "https://music.apple.com/album/77"),
        (_edition("tidal", "88"), "https://tidal.com/browse/album/88"),
        (
            _edition("musicbrainz", "rel-1", family_identifier="rg-1"),
            "https://musicbrainz.org/release/rel-1",
        ),
        (
            _edition("musicbrainz", "rg-1", family_identifier="rg-1"),
            "https://musicbrainz.org/release-group/rg-1",
        ),
        (_edition("lastfm", "Caribou::Swim"), None),
    ],
    ids=lambda value: (
        value.record.connector_name if value and hasattr(value, "record") else ""
    ),
)
async def test_an_edition_links_to_its_own_page(uow, edition, url) -> None:
    connectors = uow.get_album_connector_repository()
    album = make_album("Swim")
    connectors.get_full_mappings.return_value = {album.id: [edition]}

    result = await _detail(uow, album)

    (mapping,) = result.connector_mappings
    assert mapping.external_url == url
    assert mapping.title == "Swim (Deluxe)"


async def test_a_missing_album_is_not_found(uow) -> None:
    uow.get_album_repository().get_album_by_id.return_value = None

    with pytest.raises(NotFoundError):
        await GetAlbumDetailUseCase().execute(
            GetAlbumDetailCommand(user_id="u", album_id=uuid7()), uow
        )
