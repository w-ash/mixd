"""A song whose stored record only names its artist gets linked after an import.

An older import stored no artist ids, and a credit is never linked by name.
"""

from unittest.mock import AsyncMock, patch

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.use_cases._shared import artist_credits
from src.application.use_cases._shared.after_import import complete_after_import
from src.domain.entities import ArtistCredit, ConnectorArtistCredit
from src.domain.exceptions import ConnectorAuthRequiredError
from src.domain.repositories.connector import ConnectorMappingSpec
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.connectors.apple.connector import AppleMusicConnector
from src.infrastructure.connectors.spotify.client import SpotifyTracksFetch
from src.infrastructure.connectors.spotify.connector import SpotifyConnector
from src.infrastructure.connectors.spotify.models import (
    SpotifyAlbum,
    SpotifyArtist,
    SpotifyTrack,
)
from tests.fixtures import TEST_USER_ID, make_spotify_track, make_track
from tests.fixtures.tenants import PREDICATE

AIRBAG = "airbag".ljust(22, "0")
LUCKY = "lucky".ljust(22, "0")
STUPID_CAR = "stupidcar".ljust(22, "0")


class _Spotify:
    """Spotify's track read: what it knows, what it leaves unanswered."""

    def __init__(self) -> None:
        self.tracks: dict[str, SpotifyTrack] = {}
        self.silent_about: set[str] = set()
        self.asked: list[list[str]] = []

    async def get_tracks_by_ids(self, track_ids: list[str]) -> SpotifyTracksFetch:
        self.asked.append(track_ids)
        return SpotifyTracksFetch(
            {
                i: self.tracks[i]
                for i in track_ids
                if i in self.tracks and i not in self.silent_about
            },
            frozenset(self.silent_about.intersection(track_ids)),
        )


@pytest.fixture
def spotify():
    fake = _Spotify()
    with patch.object(SpotifyConnector, "get_tracks_by_ids", fake.get_tracks_by_ids):
        yield fake


def _answer(title: str, **stated: object) -> SpotifyTrack:
    """A track by Radiohead, which Spotify now has under another id."""
    stated.setdefault("artists", [SpotifyArtist(id="radiohead", name="Radiohead")])
    return make_spotify_track("a-newer-id", title, **stated)


async def _song(
    uow: UnitOfWorkProtocol,
    title: str,
    identifier: str,
    *,
    connector: str = "spotify",
    user_id: str = TEST_USER_ID,
    credits: tuple[ConnectorArtistCredit, ...] = (ConnectorArtistCredit("Radiohead"),),
) -> None:
    """A stored song by Radiohead whose primary record only names the artist."""
    track = await uow.get_track_repository().save_track(
        make_track(
            title=title,
            artists=[ArtistCredit(credited_name=c.credited_name) for c in credits],
            user_id=user_id,
        )
    )
    _ = await uow.get_connector_repository().map_tracks_to_connectors([
        ConnectorMappingSpec(
            track=track,
            connector=connector,
            connector_id=identifier,
            match_method="direct_import",
            confidence=100,
            credits=credits,
            primary=True,
        )
    ])


async def _linked(session: AsyncSession) -> list[tuple[str, str | None]]:
    """Each song's title, and the artist that it is linked to."""
    rows = await session.execute(
        sa.text(
            "SELECT t.title, a.name FROM tracks t "
            "JOIN track_artists c ON c.track_id = t.id "
            "LEFT JOIN artists a ON a.id = c.artist_id ORDER BY 1, 2"
        )
    )
    return list(rows.tuples())


async def test_songs_are_linked_to_one_artist_and_not_read_again(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """Also when Spotify now has the song under another id."""
    for title, identifier in (("Airbag", AIRBAG), ("Lucky", LUCKY)):
        await _song(real_unit_of_work, title, identifier)
        spotify.tracks[identifier] = _answer(title)

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert await _linked(db_session) == [
        ("Airbag", "Radiohead"),
        ("Lucky", "Radiohead"),
    ]
    assert await db_session.scalar(sa.text("SELECT count(*) FROM artists")) == 1
    assert spotify.asked == [[AIRBAG, LUCKY]]


@pytest.mark.owner_role(PREDICATE)
async def test_a_record_read_for_one_user_links_the_song_of_another(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """All users share the service's records."""
    for user_id in (TEST_USER_ID, "a-stranger"):
        await _song(real_unit_of_work, "Airbag", AIRBAG, user_id=user_id)
    spotify.tracks[AIRBAG] = _answer("Airbag")

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    assert await _linked(db_session) == [("Airbag", "Radiohead"), ("Airbag", None)]

    await complete_after_import(real_unit_of_work, user_id="a-stranger")
    assert await _linked(db_session) == [("Airbag", "Radiohead")] * 2
    assert spotify.asked == [[AIRBAG]]


async def test_a_record_that_identifies_one_of_two_artists_is_read_again(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    await _song(
        real_unit_of_work,
        "Airbag",
        AIRBAG,
        credits=(
            ConnectorArtistCredit("Radiohead", connector_artist_identifier="radiohead"),
            ConnectorArtistCredit("Zero 7"),
        ),
    )
    spotify.tracks[AIRBAG] = _answer(
        "Airbag",
        artists=[
            SpotifyArtist(id="radiohead", name="Radiohead"),
            SpotifyArtist(id="zero-7", name="Zero 7"),
        ],
    )

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert await _linked(db_session) == [("Airbag", "Radiohead"), ("Airbag", "Zero 7")]


async def test_a_song_does_not_go_on_the_album_of_its_newer_id(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """Spotify can keep the newer one on a compilation."""
    await _song(real_unit_of_work, "Airbag", AIRBAG)
    compilation = SpotifyAlbum(id="the-best-of", name="The Best Of", album_type="album")
    spotify.tracks[AIRBAG] = _answer("Airbag", album=compilation, track_number=2)

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert await _linked(db_session) == [("Airbag", "Radiohead")]
    on_an_album = sa.text("SELECT count(*) FROM tracks WHERE album_id IS NOT NULL")
    assert await db_session.scalar(on_an_album) == 0


async def test_a_song_keeps_the_album_that_its_record_named(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """The newer id's album is another one, so the answer names none."""
    await _song(real_unit_of_work, "Airbag", AIRBAG)
    named = sa.text("UPDATE connector_tracks SET album = 'OK Computer'")
    _ = await db_session.execute(named)
    spotify.tracks[AIRBAG] = _answer("Airbag")

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    stored = await db_session.scalar(sa.text("SELECT album FROM connector_tracks"))
    assert stored == "OK Computer"


async def test_a_song_that_credits_two_of_a_group_parts_them(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """MusicBrainz says that the two are one act. A song that has both says no."""
    both = [
        SpotifyArtist(id="radiohead", name="Radiohead"),
        SpotifyArtist(id="on-a-friday", name="On a Friday"),
    ]
    for title, identifier, artist in (
        ("Airbag", AIRBAG, both[0]),
        ("Lucky", LUCKY, both[1]),
    ):
        await _song(
            real_unit_of_work,
            title,
            identifier,
            credits=(ConnectorArtistCredit(artist.name),),
        )
        spotify.tracks[identifier] = _answer(title, artists=[artist])
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    _ = await db_session.execute(sa.text("UPDATE artists SET page_mbid = 'mb-1'"))
    members = sa.text("SELECT count(*) FROM artists WHERE lead_id IS NOT NULL")

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    assert await db_session.scalar(members) == 1

    names = tuple(ConnectorArtistCredit(artist.name) for artist in both)
    await _song(real_unit_of_work, "Stupid Car", STUPID_CAR, credits=names)
    spotify.tracks[STUPID_CAR] = _answer("Stupid Car", artists=both)
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert await db_session.scalar(members) == 0


@pytest.mark.parametrize(
    "answer",
    [
        None,
        _answer(""),
        _answer("Airbag", artists=[]),
        _answer("Airbag", artists=[SpotifyArtist(name="Radiohead")]),
    ],
    ids=["nothing", "no title", "no artists", "no artist ids"],
)
async def test_a_song_that_spotify_cannot_identify_waits(
    db_session: AsyncSession,
    real_unit_of_work: UnitOfWorkProtocol,
    spotify: _Spotify,
    answer: SpotifyTrack | None,
):
    """Imports can run every half hour. The stored record stays as it was."""
    await _song(real_unit_of_work, "Airbag", AIRBAG)
    if answer:
        spotify.tracks[AIRBAG] = answer

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    assert spotify.asked == [[AIRBAG]]
    stored = await db_session.scalar(sa.text("SELECT title FROM connector_tracks"))
    assert stored == "Airbag"

    # The wait ends, and Spotify knows the song by then.
    _ = await db_session.execute(
        sa.text("UPDATE resolution_negatives SET check_again = now()")
    )
    spotify.tracks[AIRBAG] = _answer("Airbag")
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert await _linked(db_session) == [("Airbag", "Radiohead")]
    waiting = sa.text("SELECT count(*) FROM resolution_negatives")
    assert await db_session.scalar(waiting) == 0


@pytest.mark.parametrize(
    ("identifier", "answer", "listed"),
    [
        (AIRBAG, None, [AIRBAG]),
        (AIRBAG, _answer(""), []),
        (AIRBAG, _answer("Airbag", artists=[SpotifyArtist(name="Radiohead")]), []),
        ("spotify:local:airbag", None, []),
    ],
    ids=["not known", "no title", "no artist ids", "malformed"],
)
async def test_only_an_id_that_spotify_does_not_know_looks_dead(
    db_session: AsyncSession,
    real_unit_of_work: UnitOfWorkProtocol,
    spotify: _Spotify,
    identifier: str,
    answer: SpotifyTrack | None,
    listed: list[str],
):
    """Three reads, over ten days, that do not identify the song's artist."""
    await _song(real_unit_of_work, "Airbag", identifier)
    if answer:
        spotify.tracks[identifier] = answer

    for _ in range(3):
        await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
        _ = await db_session.execute(
            sa.text(
                "UPDATE resolution_negatives SET check_again = now(), "
                "created_at = created_at - interval '5 days'"
            )
        )

    negatives = real_unit_of_work.get_resolution_negative_repository()
    dead = await negatives.list_negatives(user_id=TEST_USER_ID, kind="dead_id")
    assert [one.connector_track_identifier for one in dead] == listed


@pytest.mark.parametrize("fault", ["signed out", "database error"])
async def test_a_service_that_fails_does_not_stop_the_others(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, fault: str
):
    """Apple comes first by name. A database error ends the transaction too."""
    await _song(real_unit_of_work, "Airbag", AIRBAG, connector="apple")
    await _song(real_unit_of_work, "Lucky", LUCKY)

    async def fail(_identifiers: object) -> None:
        if fault == "database error":
            _ = await db_session.execute(sa.text("SELECT 1 / 0"))
        raise ConnectorAuthRequiredError("apple")

    failing = AsyncMock(side_effect=fail)
    spotify = _Spotify()
    spotify.tracks[LUCKY] = _answer("Lucky")

    with (
        patch.object(AppleMusicConnector, "get_track_payloads", failing),
        patch.object(SpotifyConnector, "get_tracks_by_ids", spotify.get_tracks_by_ids),
    ):
        await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    failing.assert_awaited_once_with((AIRBAG,))
    assert await _linked(db_session) == [("Airbag", None), ("Lucky", "Radiohead")]


async def test_a_song_without_an_answer_is_asked_about_by_the_next_import(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """A failed request says nothing about its songs, and costs no other song."""
    for title, identifier in (("Airbag", AIRBAG), ("Lucky", LUCKY)):
        await _song(real_unit_of_work, title, identifier)
        spotify.tracks[identifier] = _answer(title)

    spotify.silent_about = {AIRBAG}
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    assert await _linked(db_session) == [("Airbag", None), ("Lucky", "Radiohead")]

    spotify.silent_about = set()
    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)
    assert await _linked(db_session) == [
        ("Airbag", "Radiohead"),
        ("Lucky", "Radiohead"),
    ]


async def test_an_outage_ends_the_reads(
    real_unit_of_work: UnitOfWorkProtocol,
    spotify: _Spotify,
    monkeypatch: pytest.MonkeyPatch,
):
    """Also when a batch has a malformed id, which Spotify is not asked about."""
    monkeypatch.setattr(artist_credits, "_BATCH_SONGS", 2)
    songs = (("Local", "0-malformed"), ("Airbag", AIRBAG), ("Lucky", LUCKY))
    for title, identifier in songs:
        await _song(real_unit_of_work, title, identifier)
    spotify.silent_about = {AIRBAG, LUCKY}

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert spotify.asked == [[AIRBAG]]


async def test_a_malformed_id_costs_no_other_song(
    db_session: AsyncSession, real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    """Spotify refuses a whole request for one of them."""
    await _song(real_unit_of_work, "Airbag", AIRBAG)
    await _song(real_unit_of_work, "Lucky", "spotify:local:lucky")
    spotify.tracks[AIRBAG] = _answer("Airbag")

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert spotify.asked == [[AIRBAG]]
    assert await _linked(db_session) == [("Airbag", "Radiohead"), ("Lucky", None)]


async def test_a_song_of_another_service_is_not_read_from_spotify(
    real_unit_of_work: UnitOfWorkProtocol, spotify: _Spotify
):
    await _song(real_unit_of_work, "Lucky", "a-page", connector="lastfm")

    await complete_after_import(real_unit_of_work, user_id=TEST_USER_ID)

    assert spotify.asked == []
