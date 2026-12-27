"""The import's minting step: which minters run, and what a failure costs.

``uow.mint_canonicals()`` delegates here. The two walks are tested on their
own; the question is the order, the savepoints, and the best-effort policy.
"""

from unittest.mock import MagicMock
from uuid import uuid7

import pytest

from src.config import create_matching_config
from src.domain.entities import ArtistCredit, ConnectorArtistCredit, Track
from src.domain.entities.album import ConnectorAlbum, ConnectorAlbumPlacement
from src.domain.entities.album_facts import AlbumFacts
from src.domain.matching.album_resolution import AlbumSource
from src.domain.repositories.minting import MintSummary
from src.infrastructure.persistence.album_minting import album_minter
from src.infrastructure.persistence.minting import mint_canonicals
from tests.fixtures import (
    TEST_USER_ID,
    make_mock_album_repo,
    make_mock_artist_minter,
    make_mock_connector_record_repo,
    make_mock_uow,
    make_track,
)

SOURCE = AlbumSource(
    "t1",
    ConnectorAlbumPlacement(
        album_identifier="al-1",
        title="Swim",
        artists=(ConnectorArtistCredit(credited_name="Caribou"),),
        facts=AlbumFacts(),
        disc_number=None,
        track_number=None,
    ),
    (ConnectorArtistCredit("Caribou", "ar-1"),),
)
RECORD = ConnectorAlbum("spotify", "al-1", "Swim", artists=())


def _uow(artist_minter: MagicMock) -> MagicMock:
    return make_mock_uow(
        artist_minter=artist_minter,
        album_connector_repo=make_mock_connector_record_repo(
            find_records={"al-1": RECORD},
        ),
    )


async def _mint(uow: MagicMock, canonical: Track) -> int:
    return await mint_canonicals(
        uow,
        "spotify",
        [SOURCE],
        {"t1": canonical},
        user_id=TEST_USER_ID,
        config=create_matching_config(),
    )


async def test_the_albums_follow_the_artists_in_a_savepoint_of_their_own():
    artist_minter = make_mock_artist_minter(needs_pass=True)
    uow = _uow(artist_minter)
    canonical = make_track(artist="Caribou")

    _ = await _mint(uow, canonical)

    (credits,) = artist_minter.mint.await_args.args[1]
    assert (credits.key, credits.credits) == ("t1", SOURCE.track_artists)
    albums = uow.get_album_repository()
    ((album,),) = albums.save_albums.await_args.args
    assert album.title == "Swim"
    albums.set_track_albums.assert_awaited_once_with(
        {canonical.id: album.id}, user_id=TEST_USER_ID
    )
    # Once the tracks are on the album, they are evidence for its artists.
    albums.link_credit_artists.assert_awaited_once_with(
        [album.id], user_id=TEST_USER_ID
    )
    assert uow.savepoint.call_count == 2


@pytest.mark.parametrize("joined", [True, False])
async def test_a_new_album_that_no_track_joined_is_discarded(joined: bool):
    """A track can be on an album by now that the batch's own copy lacks."""
    albums = make_mock_album_repo(set_track_albums=int(joined))

    async def _tracks(album_ids, *, user_id):
        return dict.fromkeys(album_ids, int(joined))

    albums.count_tracks_by_album.side_effect = _tracks
    uow = make_mock_uow(
        album_repo=albums,
        album_connector_repo=make_mock_connector_record_repo(
            find_records={"al-1": RECORD}
        ),
    )

    summary = await album_minter(uow).mint(
        "spotify",
        [SOURCE],
        {"t1": make_track(artist="Caribou")},
        user_id=TEST_USER_ID,
        config=create_matching_config(),
    )

    ((album,),) = albums.save_albums.await_args.args
    discarded = [call.args[0] for call in albums.discard.await_args_list]
    assert discarded == ([] if joined else [[album.id]])
    assert summary == MintSummary(created=int(joined), linked=int(joined))


async def test_a_batch_with_nothing_to_mint_opens_no_savepoint():
    uow = _uow(make_mock_artist_minter())
    canonical = make_track(
        artists=[ArtistCredit("Caribou", artist_id=uuid7())], album_id=uuid7()
    )

    placed = await _mint(uow, canonical)

    assert placed == 0
    uow.savepoint.assert_not_called()
    uow.get_album_connector_repository().find_records.assert_not_awaited()


async def test_a_failed_artist_pass_costs_neither_the_import_nor_the_albums():
    artist_minter = make_mock_artist_minter(needs_pass=True)
    artist_minter.mint.side_effect = ValueError("bad row")
    uow = _uow(artist_minter)

    canonical = make_track(artist="Caribou")
    albums = uow.get_album_repository()
    albums.set_track_albums.return_value = 1

    placed = await _mint(uow, canonical)

    assert placed == 1
    ((album,),) = albums.save_albums.await_args.args
    assert album.title == "Swim"
    albums.set_track_albums.assert_awaited_once_with(
        {canonical.id: album.id}, user_id=TEST_USER_ID
    )


async def test_transient_contention_reaches_the_callers_retry_policy():
    class Deadlock(Exception):
        sqlstate = "40P01"

    artist_minter = make_mock_artist_minter(needs_pass=True)
    artist_minter.mint.side_effect = Deadlock
    uow = _uow(artist_minter)

    with pytest.raises(Deadlock):
        _ = await _mint(uow, make_track(artist="Caribou"))
