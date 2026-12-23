"""One library, put on albums three ways: imported, backfilled, and placed by a run.

An import decides in Python, and migration 068 in SQL. The enrichment run gives
stored rows to the import's code. The awkward titles below must come out alike.
"""

from collections.abc import Sequence
from itertools import starmap
from typing import Final
from uuid import UUID, uuid7

import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from src.application.services.track_resolution import TrackResolutionService
from src.application.use_cases._shared.album_placement import place_library_tracks
from src.application.use_cases.relink_connector_track import (
    RelinkConnectorTrackCommand,
    RelinkConnectorTrackUseCase,
)
from src.application.use_cases.unlink_connector_track import (
    UnlinkConnectorTrackCommand,
    UnlinkConnectorTrackUseCase,
)
from src.domain.entities import ConnectorTrack
from src.infrastructure.persistence.database.backfills import (
    backfill_albums_sql,
    backfill_connector_albums_sql,
    backfill_connector_track_albums_sql,
)
from src.infrastructure.persistence.repositories.factories import get_unit_of_work
from tests.fixtures import TEST_USER_ID, make_connector_track
from tests.fixtures.tenants import as_owner

# (artist, service album id, album title, stated format, track titles). No id is
# a track that only names its album.
_LIBRARY: Final[Sequence[tuple[str, str | None, str, str | None, str]]] = (
    # Editions of one album, and a track that names it.
    ("Radiohead", "okc", "OK Computer", None, "Airbag"),
    ("Radiohead", "okc-deluxe", "OK Computer (Deluxe Edition)", None, "Lull"),
    ("Radiohead", "okc-2017", "ok computer - Remastered 2017", "album", "Lucky"),
    ("Radiohead", None, "OK Computer", None, "Electioneering"),
    ("Sigur R\u00f3s", "ab", "\u00c1g\u00e6tis byrjun", None, "Starálfur"),
    (
        "Sigur R\u00f3s",
        "ab-2",
        "\u00c1G\u00c6TIS BYRJUN (Remaster)",
        None,
        "Olsen Olsen",
    ),
    # The LP and its single, and a track that can mean either.
    ("Caribou", "swim", "Swim", "album", "Kaili"),
    ("Caribou", "swim-single", "Swim", "single", "Leave House"),
    ("Caribou", None, "Swim", None, "Bowls"),
    # Two services that do not say, and one has only the title track.
    ("Blur", "parklife", "Parklife", None, "Girls & Boys"),
    ("Blur", "parklife-2", "Parklife", None, "Parklife (Edit)"),
    ("Blur", "parklife-3", "Parklife (Special Edition)", "album", "Parklife"),
    ("Blur", None, "Parklife", None, "End of a Century"),
    # Named after the artist.
    ("Weezer", "blue", "Weezer", "album", "Buddy Holly"),
    ("Weezer", "green", "Weezer", "album", "Hash Pipe"),
    ("The Beatles", "white", "The Beatles", None, "Blackbird"),
    (
        "The Beatles",
        "white-2018",
        "The Beatles (2018 Mix / Super Deluxe)",
        None,
        "Piggies",
    ),
    # Titles that artists use again.
    ("Queen", "gh1", "Greatest Hits", None, "Bohemian Rhapsody"),
    ("Queen", "gh2", "Greatest Hits (Remastered)", None, "Radio Ga Ga"),
    ("Erykah Badu", "live1", "Live", None, "Tyrone"),
    ("Erykah Badu", "live2", "Live", None, "Rimshot"),
    ("Aphex Twin", "comp1", "Classics", "compilation", "Digeridoo"),
    ("Aphex Twin", "comp2", "Classics", "compilation", "Flaphead"),
    # A re-recording and its own edition; a concert and the studio album.
    ("Taylor Swift", "1989", "1989 (Deluxe)", "album", "Style"),
    ("Taylor Swift", "1989tv", "1989 (Taylor's Version)", "album", "Clean"),
    ("Taylor Swift", "1989tvd", "1989 (Taylor's Version) [Deluxe]", "album", "Slut!"),
    ("The Who", "leeds", "Leeds", None, "Tattoo"),
    ("The Who", "leeds-live", "Leeds (Live / Remastered)", None, "Fortune Teller"),
    # Various artists: two of each, so that nobody has most of the tracks.
    ("Beck", "now45", "Now 45", None, "Loser"),
    ("Feist", "now45", "Now 45", None, "Mushaboom"),
    ("Moby", "now45-us", "Now 45", None, "Porcelain"),
    ("Tycho", "now45-us", "Now 45", None, "Awake"),
)

_ALBUMS: Final = {
    frozenset(tracks)
    for tracks in (
        ("Airbag", "Lull", "Lucky", "Electioneering"),
        ("Starálfur", "Olsen Olsen"),
        ("Kaili",),
        ("Leave House",),
        ("Girls & Boys", "Parklife"),
        ("Parklife (Edit)",),
        ("Buddy Holly",),
        ("Hash Pipe",),
        ("Blackbird",),
        ("Piggies",),
        ("Bohemian Rhapsody",),
        ("Radio Ga Ga",),
        ("Tyrone",),
        ("Rimshot",),
        ("Digeridoo",),
        ("Flaphead",),
        ("Style",),
        ("Clean", "Slut!"),
        ("Tattoo",),
        ("Fortune Teller",),
        ("Loser", "Mushaboom"),
        ("Porcelain", "Awake"),
    )
}
_UNPLACED: Final = {"Bowls", "End of a Century"}


def _payload(
    artist: str,
    album_id: str | None,
    album: str,
    album_type: str | None,
    title: str,
    *,
    connector: str = "spotify",
    run: str = "",
) -> ConnectorTrack:
    return make_connector_track(
        f"trk-{uuid7()}",
        connector,
        title=title,
        artist=artist,
        connector_artist_identifier=f"ar-{artist}{run}",
        album=album,
        album_identifier=f"{album_id}{run}" if album_id else None,
        album_metadata={"album_type": album_type} if album_type else {},
        # What a release before albums stored.
        raw_metadata={"album": {"id": f"{album_id}{run}", "name": album}}
        if album_id
        else {},
    )


async def _import(session: AsyncSession, *payloads: ConnectorTrack) -> None:
    by_connector: dict[str, list[ConnectorTrack]] = {}
    for payload in payloads:
        by_connector.setdefault(payload.connector_name, []).append(payload)
    for connector, batch in by_connector.items():
        _ = await TrackResolutionService().ingest(
            connector, batch, get_unit_of_work(session), user_id=TEST_USER_ID
        )
    session.expire_all()


async def _shelves(session: AsyncSession) -> tuple[set[frozenset[str]], set[str]]:
    """The track titles on each album, and those on none."""
    rows = await session.execute(
        sa.text(
            "SELECT album_id, array_agg(title) FROM tracks "
            "WHERE user_id = :user GROUP BY album_id"
        ),
        {"user": TEST_USER_ID},
    )
    shelves = {album_id: frozenset(titles) for album_id, titles in rows}
    unplaced = shelves.pop(None, frozenset())
    return set(shelves.values()), set(unplaced)


async def _forget_albums(session: AsyncSession) -> None:
    """Leave the rows as a release before albums does, payload formats aside."""
    async with as_owner(session):
        for statement in (
            "UPDATE tracks SET album_id = NULL",
            "UPDATE connector_tracks SET connector_album_id = NULL",
            "DELETE FROM albums",
        ):
            _ = await session.execute(sa.text(statement))
    session.expire_all()


async def test_an_import_the_backfill_and_a_run_agree(db_session: AsyncSession):
    await _import(db_session, *starmap(_payload, _LIBRARY))
    imported = await _shelves(db_session)

    await _forget_albums(db_session)
    async with as_owner(db_session):
        every_row = {"connector_track_ids": None}
        for statement in (
            backfill_connector_albums_sql(),
            backfill_connector_track_albums_sql(),
        ):
            _ = await db_session.execute(sa.text(statement), every_row)
        _ = await db_session.execute(sa.text(backfill_albums_sql()))
    backfilled = await _shelves(db_session)

    await _forget_albums(db_session)
    uow = get_unit_of_work(db_session)
    placed = await place_library_tracks(uow, user_id=TEST_USER_ID)
    by_a_run = await _shelves(db_session)

    assert imported == (_ALBUMS, _UNPLACED)
    assert backfilled == imported
    assert by_a_run == imported
    assert placed == len(_LIBRARY) - len(_UNPLACED)
    # Nothing is left to do.
    assert await place_library_tracks(uow, user_id=TEST_USER_ID) == 0


class TestOneAlbumPage:
    """The story: Spotify, its deluxe edition, Tidal, and Last.fm."""

    async def test_every_service_leads_to_one_album(self, db_session: AsyncSession):
        run = f"-{uuid7()}"
        for payload in (
            _payload("Radiohead", "sp", "OK Computer", "album", "Airbag", run=run),
            _payload(
                "Radiohead", "sp-d", "OK Computer (Deluxe)", "album", "Lull", run=run
            ),
            _payload(
                "Radiohead",
                "td",
                "OK Computer",
                "album",
                "Lucky",
                connector="tidal",
                run=run,
            ),
            _payload(
                "Radiohead", None, "OK Computer", None, "Let Down", connector="lastfm"
            ),
        ):
            await _import(db_session, payload)

        assert await _shelves(db_session) == (
            {frozenset({"Airbag", "Lull", "Lucky", "Let Down"})},
            set(),
        )
        mapped = await db_session.execute(
            sa.text(
                "SELECT connector_name, is_primary, match_method FROM album_mappings "
                "ORDER BY connector_name, is_primary DESC"
            )
        )
        assert [tuple(row) for row in mapped] == [
            ("spotify", True, "direct"),
            ("spotify", False, "artist_title"),
            ("tidal", True, "artist_title"),
        ]

    async def test_a_name_alone_mints_no_album(self, db_session: AsyncSession):
        await _import(
            db_session,
            _payload(
                "Radiohead", None, "OK Computer", None, "Let Down", connector="lastfm"
            ),
        )
        uow = get_unit_of_work(db_session)
        assert await place_library_tracks(uow, user_id=TEST_USER_ID) == 0

        assert await _shelves(db_session) == (set(), {"Let Down"})

        # The album comes later, and the next run finds the track.
        await _import(
            db_session, _payload("Radiohead", "sp", "OK Computer", "album", "Airbag")
        )
        assert await place_library_tracks(uow, user_id=TEST_USER_ID) == 1
        assert await _shelves(db_session) == (
            {frozenset({"Airbag", "Let Down"})},
            set(),
        )


class TestAMappingThatMoves:
    """A service record that leaves a track takes the album it states with it."""

    async def _track(self, session: AsyncSession, title: str) -> UUID:
        found = await session.scalar(
            sa.text("SELECT id FROM tracks WHERE title = :title"), {"title": title}
        )
        assert found is not None
        return found

    async def _library(self, session: AsyncSession) -> tuple[UUID, UUID, UUID]:
        """Two tracks on one album, and one on none: a mapping and both tracks."""
        await _import(
            session,
            _payload("Radiohead", "okc", "OK Computer", "album", "Airbag"),
            _payload("Radiohead", "okc", "OK Computer", "album", "Lucky"),
        )
        await _import(
            session,
            _payload("Radiohead", None, "Kid A", None, "Idioteque", connector="lastfm"),
        )
        assert await _shelves(session) == (
            {frozenset({"Airbag", "Lucky"})},
            {"Idioteque"},
        )
        holder = await self._track(session, "Airbag")
        # So that only the service record says which album it is on.
        _ = await session.execute(
            sa.text("UPDATE tracks SET album = NULL WHERE id = :id"), {"id": holder}
        )
        mapping = await session.scalar(
            sa.text("SELECT id FROM track_mappings WHERE track_id = :id"),
            {"id": holder},
        )
        session.expire_all()
        return mapping, holder, await self._track(session, "Idioteque")

    async def test_a_relink_moves_the_album_too(self, db_session: AsyncSession):
        mapping, holder, target = await self._library(db_session)

        _ = await RelinkConnectorTrackUseCase().execute(
            RelinkConnectorTrackCommand(
                user_id=TEST_USER_ID,
                mapping_id=mapping,
                new_track_id=target,
                current_track_id=holder,
            ),
            get_unit_of_work(db_session),
        )

        assert await _shelves(db_session) == (
            {frozenset({"Lucky", "Idioteque"})},
            {"Airbag"},
        )

    async def test_an_unlink_gives_the_album_to_the_new_track(
        self, db_session: AsyncSession
    ):
        mapping, holder, _ = await self._library(db_session)

        result = await UnlinkConnectorTrackUseCase().execute(
            UnlinkConnectorTrackCommand(
                user_id=TEST_USER_ID, mapping_id=mapping, current_track_id=holder
            ),
            get_unit_of_work(db_session),
        )

        placed = await db_session.execute(
            sa.text(
                "SELECT t.id, a.title FROM tracks t "
                "LEFT JOIN albums a ON a.id = t.album_id WHERE t.title = 'Airbag'"
            )
        )
        assert {tuple(row) for row in placed} == {
            (holder, None),
            (result.orphan_track_id, "OK Computer"),
        }

    async def test_a_track_that_another_service_keeps_there_stays(
        self, db_session: AsyncSession
    ):
        mapping, holder, target = await self._library(db_session)
        tidal = _payload(
            "Radiohead", "td", "OK Computer", "album", "No Surprises", connector="tidal"
        )
        await _import(db_session, tidal)
        _ = await db_session.execute(
            sa.text(
                "UPDATE track_mappings SET track_id = :holder "
                "WHERE connector_name = 'tidal'"
            ),
            {"holder": holder},
        )
        db_session.expire_all()

        _ = await RelinkConnectorTrackUseCase().execute(
            RelinkConnectorTrackCommand(
                user_id=TEST_USER_ID,
                mapping_id=mapping,
                new_track_id=target,
                current_track_id=holder,
            ),
            get_unit_of_work(db_session),
        )

        assert await _shelves(db_session) == (
            {frozenset({"Airbag", "Lucky", "Idioteque", "No Surprises"})},
            set(),
        )
