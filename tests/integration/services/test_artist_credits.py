"""A song whose stored record only names its artist gets linked after an import.

An older import stored no artist ids, and a credit is never linked by name.
"""

from unittest.mock import patch

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.use_cases._shared import artist_credits
from src.application.use_cases._shared.after_import import complete_after_import
from src.domain.entities import ConnectorArtistCredit
from src.domain.repositories.connector import ConnectorMappingSpec
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors.spotify.client import SpotifyTracksFetch
from src.infrastructure.connectors.spotify.connector import SpotifyConnector
from src.infrastructure.connectors.spotify.models import SpotifyArtist, SpotifyTrack
from tests.fixtures import TEST_USER_ID, make_spotify_track, make_track


class _Spotify:
    """Spotify's track read: what it knows, what it leaves unanswered."""

    def __init__(self) -> None:
        self.tracks: dict[str, SpotifyTrack] = {}
        self.silent_about: set[str] = set()
        self.asked: list[list[str]] = []

    async def get_tracks_by_ids(self, track_ids: list[str]) -> SpotifyTracksFetch:
        self.asked.append(track_ids)
        return SpotifyTracksFetch(
            {i: self.tracks[i] for i in track_ids if i in self.tracks},
            frozenset(self.silent_about.intersection(track_ids)),
        )


@pytest.fixture
def spotify():
    fake = _Spotify()
    with patch.object(SpotifyConnector, "get_tracks_by_ids", fake.get_tracks_by_ids):
        yield fake


def _answer(
    title: str, *, track_id: str = "a-newer-id", artist_id: str = "radiohead"
) -> SpotifyTrack:
    return make_spotify_track(
        track_id, title, artists=[SpotifyArtist(id=artist_id, name="Radiohead")]
    )


async def _song(
    uow: UnitOfWorkProtocol,
    title: str,
    identifier: str,
    *,
    connector: str = "spotify",
    artist_id: str | None = None,
) -> None:
    """A stored song by Radiohead, and its primary record on one service."""
    track = await uow.get_track_repository().save_track(
        make_track(title=title, artist="Radiohead")
    )
    _ = await uow.get_connector_repository().map_tracks_to_connectors([
        ConnectorMappingSpec(
            track=track,
            connector=connector,
            connector_id=identifier,
            match_method="direct_import",
            confidence=100,
            credits=(ConnectorArtistCredit("Radiohead", artist_id),),
            primary=True,
        )
    ])


async def _linked(session: AsyncSession) -> dict[str, str | None]:
    """The artist that each song is linked to, by the song's title."""
    rows = await session.execute(
        sa.text(
            "SELECT t.title, a.name FROM tracks t "
            "JOIN track_artists c ON c.track_id = t.id "
            "LEFT JOIN artists a ON a.id = c.artist_id"
        )
    )
    return dict(rows.tuples().all())


async def test_songs_are_linked_to_one_artist_and_not_read_again(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """Also when Spotify now has the song under another id."""
    for title, identifier in (("Airbag", "id-1"), ("Lucky", "id-2")):
        await _song(real_unit_of_work, title, identifier)
        spotify.tracks[identifier] = _answer(title)

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert await _linked(db_session) == {"Airbag": "Radiohead", "Lucky": "Radiohead"}
    assert await db_session.scalar(sa.text("SELECT count(*) FROM artists")) == 1
    assert spotify.asked == [["id-1", "id-2"]]


@pytest.mark.parametrize(
    "answer",
    [
        pytest.param(None, id="unknown to Spotify"),
        pytest.param(_answer("Airbag", artist_id=""), id="no artist id"),
        pytest.param(_answer(""), id="no title"),
    ],
)
async def test_a_song_that_cannot_be_identified_waits(
    db_session: AsyncSession,
    real_unit_of_work: UnitOfWorkProtocol,
    spotify: _Spotify,
    answer: SpotifyTrack | None,
):
    """Imports can run every half hour. The stored record stays as it was."""
    await _song(real_unit_of_work, "Airbag", "id-1")
    if answer:
        spotify.tracks["id-1"] = answer

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    assert spotify.asked == [["id-1"]]

    # The wait ends, and Spotify knows the song by then.
    _ = await db_session.execute(
        sa.text("UPDATE resolution_negatives SET check_again = now()")
    )
    spotify.tracks["id-1"] = _answer("Airbag")
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert await _linked(db_session) == {"Airbag": "Radiohead"}
    waiting = sa.text("SELECT count(*) FROM resolution_negatives")
    assert await db_session.scalar(waiting) == 0


async def test_a_song_without_an_answer_is_asked_about_by_the_next_import(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """A failed request says nothing about its songs, and costs no other song."""
    for title, identifier in (("Airbag", "id-1"), ("Lucky", "id-2")):
        await _song(real_unit_of_work, title, identifier)
        spotify.tracks[identifier] = _answer(title)
    spotify.silent_about = {"id-1"}
    answered = spotify.tracks.pop("id-1")

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    assert await _linked(db_session) == {"Airbag": None, "Lucky": "Radiohead"}

    spotify.silent_about = set()
    spotify.tracks["id-1"] = answered
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    assert await _linked(db_session) == {"Airbag": "Radiohead", "Lucky": "Radiohead"}


async def test_an_outage_ends_the_step(
    real_unit_of_work: UnitOfWorkProtocol,
    spotify: _Spotify,
    monkeypatch: pytest.MonkeyPatch,
):
    monkeypatch.setattr(artist_credits, "_BATCH_SONGS", 1)
    for title, identifier in (("Airbag", "id-1"), ("Lucky", "id-2")):
        await _song(real_unit_of_work, title, identifier)
    spotify.silent_about = {"id-1", "id-2"}

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert spotify.asked == [["id-1"]]


async def test_only_songs_whose_spotify_record_lacks_the_ids_are_read(
    real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """A credit can stay unlinked although the record has ids: "Various Artists"."""
    await _song(real_unit_of_work, "Airbag", "id-1", artist_id="radiohead")
    await _song(real_unit_of_work, "Lucky", "a-page", connector="lastfm")

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert spotify.asked == []
