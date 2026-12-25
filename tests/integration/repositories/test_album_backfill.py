"""What the album backfill statements of migration 068 make of the stored rows.

Which tracks share an album, what the album is called and credited to, which
payload dumps name an album, and that a re-run changes nothing.
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid7

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.entities import ArtistCredit
from src.domain.entities.artist import VARIOUS_ARTISTS_SENTINELS
from src.domain.matching.album_resolution import strip_edition_qualifiers
from src.infrastructure.persistence.database.backfills import (
    backfill_albums_sql,
    backfill_connector_albums_sql,
    backfill_connector_track_albums_sql,
)
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBConnectorAlbum,
    DBConnectorTrack,
    DBTrackArtist,
    DBTrackMapping,
)
from src.infrastructure.persistence.repositories._shared.credits import (
    write_canonical_credits,
)
from src.infrastructure.persistence.repositories.album import AlbumConnectorRepository
from tests.fixtures import TEST_USER_ID, seed_db_connector_track, seed_db_track
from tests.fixtures.tenants import RUNS_AS_OWNER

pytestmark = pytest.mark.owner_role(RUNS_AS_OWNER)

# Album titles as services write them, one per shape the stripper meets.
_TITLES = (
    "Nevermind",
    "Nevermind (Remastered)",
    "Nevermind (30th Anniversary Super Deluxe)",
    "Nevermind (2011 Re-Master)",
    "Nevermind (Expanded & Remastered) [Bonus Tracks]",
    "Rumours (Collector's Edition)",
    "Rumours (Collector\u2019s Edition)",
    "The Beatles (2018 Mix / Super Deluxe)",
    "Pet Sounds (Original Mono & Stereo Mix Version)",
    "OK Computer OKNOTOK 1997 2017",
    "Blue Lines (2012 Mix/Master) [Remastered]",
    "In Rainbows (Disk 2)",
    "Discovery - Remastered 2009",
    "Discovery \u2014 DELUXE EDITION",
    "Rounds-Remastered",
    # A word that is no edition word keeps the whole qualifier.
    "Homework - Live",
    "Leeds (Live / Remastered)",
    "1989 (Taylor's Version)",
    "1989 (Taylor's Version) [Deluxe]",
    "Selected - Stereophonic",
    "Spider-Man: Into the Spider-Verse",
    # Unbalanced, mismatched, nested, and leading brackets.
    "Loveless (Remastered",
    "Loveless Remastered)",
    "Vespertine (Deluxe]",
    "Kid A (Mnesia (Reissue))",
    "(What's the Story) Morning Glory? (Remastered)",
    "(Remastered)",
    "\u00c1g\u00e6tis byrjun (Remaster)",
    "  Untrue (Bonus Tracks)  ",
    "Dummy\t(2024 Remaster)\n",
    # Whitespace that the two regex engines class differently.
    "\u00a0Third\u00a0(Deluxe\u2003Edition)\u00a0",
    "Portishead\u3000-\u00a0Remastered\x1c",
)


async def _seed_connector_album(
    session: AsyncSession, title: str, *, connector: str = "spotify"
) -> DBConnectorAlbum:
    album = DBConnectorAlbum(
        connector_name=connector,
        connector_album_identifier=f"alb-{uuid7()}",
        title=title,
        raw_metadata={},
    )
    session.add(album)
    await session.flush()
    return album


async def _seed_track(
    session: AsyncSession,
    album: str,
    names: tuple[str, ...] = ("Radiohead",),
    *,
    user_id: str = TEST_USER_ID,
    **track: Any,
) -> UUID:
    """A track alone on a service album of this title."""
    edition = await _seed_connector_album(session, album)
    return await _seed_linked_track(session, edition, *names, user_id=user_id, **track)


async def _seed_unlinked_track(
    session: AsyncSession,
    album: str | None,
    names: tuple[str, ...] = ("Radiohead",),
    *,
    user_id: str = TEST_USER_ID,
    artist_normalized: str | None = None,
    artist_id: UUID | None = None,
    **columns: Any,
) -> UUID:
    """One track and its credit rows; ``artist_id`` resolves the first credit."""
    track = await seed_db_track(
        session,
        user_id=user_id,
        album=album,
        artists={"names": list(names)},
        artist_normalized=artist_normalized,
        **columns,
    )
    credits = [
        ArtistCredit(credited_name=name, artist_id=artist_id if index == 0 else None)
        for index, name in enumerate(names)
    ]
    await write_canonical_credits(
        session, DBTrackArtist.track_id, {track.id: (user_id, credits)}
    )
    return track.id


async def _album_of(session: AsyncSession, track_id: UUID) -> tuple | None:
    """``(album id, title, is_various)`` of the album a track sits on."""
    result = await session.execute(
        sa.text(
            "SELECT a.id, a.title, a.is_various FROM tracks t "
            "JOIN albums a ON a.id = t.album_id AND a.user_id = t.user_id "
            "WHERE t.id = :track"
        ),
        {"track": track_id},
    )
    row = result.one_or_none()
    return tuple(row) if row is not None else None


async def _credits(session: AsyncSession, album_id: UUID) -> list[tuple]:
    result = await session.execute(
        sa.text(
            "SELECT position, credited_name, artist_id, user_id FROM album_artists "
            "WHERE album_id = :album ORDER BY position"
        ),
        {"album": album_id},
    )
    return [tuple(row) for row in result]


async def _backfill(session: AsyncSession) -> None:
    await session.execute(sa.text(backfill_albums_sql()))


class TestTheSqlAgreesWithTheDomain:
    """The statement carries a frozen copy of ``strip_edition_qualifiers``."""

    @pytest.mark.parametrize("title", _TITLES)
    async def test_the_album_takes_the_stripped_title(
        self, db_session: AsyncSession, title: str
    ) -> None:
        track = await _seed_track(db_session, title)

        await _backfill(db_session)

        album = await _album_of(db_session, track)
        assert album is not None
        assert album[1] == strip_edition_qualifiers(title)

    @pytest.mark.parametrize(
        "title",
        [
            "X (" + "special edition " * 500 + "!",
            "X - " + "special edition " * 500 + "!",
            "X" + " - special edition" * 500 + " - !",
        ],
        ids=["bracketed", "dashed", "many-dashes"],
    )
    async def test_a_long_run_of_edition_words_finishes(
        self, db_session: AsyncSession, title: str
    ) -> None:
        """A regex that backtracks on it would never finish."""
        track = await _seed_track(db_session, title)
        await db_session.execute(sa.text("SET LOCAL statement_timeout = '5s'"))

        await _backfill(db_session)

        album = await _album_of(db_session, track)
        assert album is not None
        assert album[1] == title


class TestWhichTracksShareAnAlbum:
    async def test_two_editions_are_two_albums(self, db_session: AsyncSession) -> None:
        """No stored payload says that the second is not the single."""
        plain = await _seed_track(db_session, "Nevermind", ("Nirvana",))
        remaster = await _seed_track(db_session, "Nevermind (Remastered)", ("Nirvana",))

        await _backfill(db_session)

        albums = [await _album_of(db_session, track) for track in (plain, remaster)]
        assert [album and album[1] for album in albums] == ["Nevermind", "Nevermind"]
        assert albums[0] != albums[1]

    async def test_one_title_by_two_artists_is_two_albums(
        self, db_session: AsyncSession
    ) -> None:
        weezer = await _seed_track(db_session, "Weezer", ("Weezer",))
        other = await _seed_track(db_session, "Weezer", ("Tribute Band",))

        await _backfill(db_session)

        assert await _album_of(db_session, weezer) != await _album_of(db_session, other)

    async def test_two_users_never_share_an_album(
        self, db_session: AsyncSession
    ) -> None:
        mine = await _seed_track(db_session, "Kid A")
        theirs = await _seed_track(db_session, "Kid A", user_id="someone-else")

        await _backfill(db_session)

        # The join in ``_album_of`` also requires the album to be the user's own.
        first, second = (
            await _album_of(db_session, mine),
            await _album_of(db_session, theirs),
        )
        assert first is not None
        assert second is not None
        assert first[0] != second[0]

    async def test_a_re_recording_is_another_album(
        self, db_session: AsyncSession
    ) -> None:
        original = await _seed_track(db_session, "1989 (Deluxe)", ("Taylor Swift",))
        again = await _seed_track(
            db_session, "1989 (Taylor's Version)", ("Taylor Swift",)
        )

        await _backfill(db_session)

        titles = [
            album[1]
            for track in (original, again)
            if (album := await _album_of(db_session, track)) is not None
        ]
        assert titles == ["1989", "1989 (Taylor's Version)"]

    @pytest.mark.parametrize(
        ("album", "names"),
        [
            ("  ", ("A",)),
            ("\t", ("A",)),
            ("\u00a0", ("A",)),
            ("Real", ()),
        ],
    )
    async def test_a_track_with_no_title_or_no_credit_gets_no_album(
        self, db_session: AsyncSession, album: str, names: tuple[str, ...]
    ) -> None:
        track = await _seed_track(db_session, album, names)

        await _backfill(db_session)

        assert await _album_of(db_session, track) is None


async def _seed_linked_track(
    session: AsyncSession,
    connector_album: DBConnectorAlbum,
    *artists: str,
    is_primary: bool = True,
    user_id: str = TEST_USER_ID,
    **track: Any,
) -> UUID:
    """A track whose live mapping reaches a connector track on this album."""
    track_id = await _seed_unlinked_track(
        session, "Track's own album", artists, user_id=user_id, **track
    )
    connector_track = await seed_db_connector_track(
        session,
        connector_name=connector_album.connector_name,
        connector_album_id=connector_album.id,
    )
    session.add(
        DBTrackMapping(
            user_id=user_id,
            track_id=track_id,
            connector_track_id=connector_track.id,
            connector_name=connector_track.connector_name,
            match_method="direct_import",
            confidence=100,
            is_primary=is_primary,
        )
    )
    await session.flush()
    return track_id


async def _mappings(session: AsyncSession, album_id: UUID) -> set[tuple]:
    """``(connector album, connector, is_primary)`` per mapping of an album."""
    result = await session.execute(
        sa.text(
            "SELECT connector_album_id, connector_name, is_primary "
            "FROM album_mappings WHERE album_id = :album"
        ),
        {"album": album_id},
    )
    return {tuple(row) for row in result}


class TestOneServiceAlbumIsOneAlbum:
    async def test_the_artist_of_most_of_its_tracks_is_its_credit(
        self, db_session: AsyncSession
    ) -> None:
        edition = await _seed_connector_album(db_session, "Mezzanine (Deluxe)")
        tracks = [
            await _seed_linked_track(db_session, edition, artist)
            for artist in ("Massive Attack", "Horace Andy", "Massive Attack")
        ]

        await _backfill(db_session)

        albums = {await _album_of(db_session, track) for track in tracks}
        (album,) = albums
        assert album is not None
        assert album[1:] == ("Mezzanine", False)
        assert await _credits(db_session, album[0]) == [
            (0, "Massive Attack", None, TEST_USER_ID)
        ]

    @pytest.mark.parametrize(
        "artists",
        [
            ("A", "B", "C"),
            # Half is not most.
            ("A", "B"),
            ("Various Artists", "Various Artists", "A"),
        ],
    )
    async def test_a_compilation_is_one_various_album_with_no_credit(
        self, db_session: AsyncSession, artists: tuple[str, ...]
    ) -> None:
        edition = await _seed_connector_album(db_session, "Now 45")
        tracks = [
            await _seed_linked_track(db_session, edition, artist) for artist in artists
        ]

        await _backfill(db_session)

        (album,) = {await _album_of(db_session, track) for track in tracks}
        assert album is not None
        assert album[1:] == ("Now 45", True)
        assert await _credits(db_session, album[0]) == []

    async def test_two_compilations_with_one_title_stay_apart(
        self, db_session: AsyncSession
    ) -> None:
        albums = []
        for _ in range(2):
            edition = await _seed_connector_album(db_session, "Greatest Hits")
            for artist in ("A", "B"):
                track = await _seed_linked_track(db_session, edition, artist)
            albums.append(track)

        await _backfill(db_session)

        first, second = [await _album_of(db_session, track) for track in albums]
        assert first is not None
        assert second is not None
        assert first[0] != second[0]

    async def test_a_name_alone_is_no_album(self, db_session: AsyncSession) -> None:
        """Nor is a second id, which can be of a compilation."""
        edition = await _seed_connector_album(db_session, "Kid A")
        linked = await _seed_linked_track(db_session, edition, "Radiohead")
        named = await _seed_unlinked_track(db_session, "Kid A")
        compilation = await _seed_connector_album(db_session, "Best Of")
        aside = await _seed_linked_track(
            db_session, compilation, "Radiohead", is_primary=False
        )

        await _backfill(db_session)

        assert await _album_of(db_session, linked) is not None
        assert await _album_of(db_session, named) is None
        assert await _album_of(db_session, aside) is None

    async def test_a_matched_musicbrainz_release_is_no_album(
        self, db_session: AsyncSession
    ) -> None:
        """It is one of the releases that the recording is on."""
        release = await _seed_connector_album(
            db_session, "Now 45", connector="musicbrainz"
        )
        track = await _seed_linked_track(db_session, release, "Radiohead")

        await _backfill(db_session)

        assert await _album_of(db_session, track) is None


class TestAlbumMappings:
    async def test_the_larger_edition_of_an_album_is_primary(
        self, db_session: AsyncSession
    ) -> None:
        """Their tracks are on one album already, which is what joins them."""
        deluxe = await _seed_connector_album(db_session, "Kid A (Deluxe)")
        plain = await _seed_connector_album(db_session, "Kid A")
        apple = await _seed_connector_album(db_session, "Kid A", connector="apple")
        album = DBAlbum(user_id=TEST_USER_ID, title="Kid A")
        db_session.add(album)
        await db_session.flush()
        for edition in (deluxe, plain, plain, apple):
            await _seed_linked_track(
                db_session, edition, "Radiohead", album_id=album.id
            )

        await _backfill(db_session)

        assert await _mappings(db_session, album.id) == {
            (plain.id, "spotify", True),
            (deluxe.id, "spotify", False),
            (apple.id, "apple", True),
        }

    async def test_the_owner_lookup_finds_the_album_with_its_credits(
        self, db_session: AsyncSession
    ) -> None:
        """What the minter and the album page do with the rows."""
        edition = await _seed_connector_album(db_session, "Kid A")
        track = await _seed_linked_track(db_session, edition, "Radiohead")

        await _backfill(db_session)

        owners = await AlbumConnectorRepository(db_session).find_owners_by_record_ids(
            [edition.id], user_id=TEST_USER_ID
        )
        album = await _album_of(db_session, track)
        assert album is not None
        assert owners[edition.id].id == album[0]
        assert [c.credited_name for c in owners[edition.id].artists] == ["Radiohead"]

    @pytest.mark.parametrize(
        ("tracks_on_older", "tracks_on_newer", "winner"),
        [(1, 2, "newer"), (2, 1, "older"), (1, 1, "older")],
    )
    async def test_an_edition_split_over_two_albums_goes_to_the_larger_then_the_older(
        self,
        db_session: AsyncSession,
        tracks_on_older: int,
        tracks_on_newer: int,
        winner: str,
    ) -> None:
        edition = await _seed_connector_album(db_session, "Kid A")
        now = datetime.now(UTC)
        albums = {
            name: DBAlbum(user_id=TEST_USER_ID, title=name, created_at=now - age)
            for name, age in (("newer", timedelta(0)), ("older", timedelta(days=1)))
        }
        db_session.add_all(albums.values())
        await db_session.flush()
        for name, count in (("older", tracks_on_older), ("newer", tracks_on_newer)):
            for _ in range(count):
                await _seed_linked_track(
                    db_session, edition, "Radiohead", album_id=albums[name].id
                )
        unplaced = await _seed_linked_track(db_session, edition, "Radiohead")

        await _backfill(db_session)

        assert await _mappings(db_session, albums[winner].id) == {
            (edition.id, "spotify", True)
        }
        album = await _album_of(db_session, unplaced)
        assert album is not None
        assert album[1] == winner


class TestAlbumCredits:
    async def test_the_primary_credit_is_the_albums_and_a_known_artist_wins(
        self, db_session: AsyncSession
    ) -> None:
        artist_id = uuid7()
        await db_session.execute(
            sa.text(
                "INSERT INTO artists (id, user_id, name, name_key, created_at, "
                "updated_at) VALUES (:id, :user, 'Caribou', 'caribou', now(), now())"
            ),
            {"id": artist_id, "user": TEST_USER_ID},
        )
        edition = await _seed_connector_album(db_session, "Swim")
        track = await _seed_linked_track(db_session, edition, "Caribou", "Koushik")
        await _seed_linked_track(db_session, edition, "Caribou", artist_id=artist_id)
        await _seed_linked_track(db_session, edition, "Caribou")

        await _backfill(db_session)

        album = await _album_of(db_session, track)
        assert album is not None
        assert await _credits(db_session, album[0]) == [
            (0, "Caribou", artist_id, TEST_USER_ID)
        ]

    @pytest.mark.parametrize("name", sorted(VARIOUS_ARTISTS_SENTINELS))
    async def test_a_sentinel_flags_the_album_instead_of_crediting_it(
        self, db_session: AsyncSession, name: str
    ) -> None:
        track = await _seed_track(db_session, "Now 45", (name.title(),))

        await _backfill(db_session)

        album = await _album_of(db_session, track)
        assert album is not None
        assert album[2] is True
        assert await _credits(db_session, album[0]) == []


class TestRerun:
    async def test_a_rerun_keeps_every_row_and_places_only_new_tracks(
        self, db_session: AsyncSession
    ) -> None:
        relinked = await _seed_track(db_session, "Kid A")
        edition = await _seed_connector_album(db_session, "Amnesiac")
        placed = await _seed_linked_track(db_session, edition, "Radiohead")
        await _backfill(db_session)
        amnesiac = await _album_of(db_session, placed)
        assert amnesiac is not None
        # A user moved a track and an enrichment retitled the album since.
        await db_session.execute(
            sa.text("UPDATE tracks SET album_id = :album WHERE id = :id"),
            {"album": amnesiac[0], "id": relinked},
        )
        await db_session.execute(
            sa.text("UPDATE albums SET title = 'Amnesiac!' WHERE id = :id"),
            {"id": amnesiac[0]},
        )
        new = await _seed_linked_track(db_session, edition, "Radiohead")

        await _backfill(db_session)

        expected = (amnesiac[0], "Amnesiac!", False)
        for track in (relinked, placed, new):
            assert await _album_of(db_session, track) == expected
        assert await _credits(db_session, amnesiac[0]) == [
            (0, "Radiohead", None, TEST_USER_ID)
        ]


async def _backfill_connector_side(session: AsyncSession) -> None:
    every_row = {"connector_track_ids": None}
    await session.execute(sa.text(backfill_connector_albums_sql()), every_row)
    await session.execute(sa.text(backfill_connector_track_albums_sql()), every_row)


async def _connector_album_of(
    session: AsyncSession, track: DBConnectorTrack
) -> tuple | None:
    """``(service album id, title, raw_metadata)`` a connector track links to."""
    result = await session.execute(
        sa.text(
            "SELECT ca.connector_album_identifier, ca.title, ca.raw_metadata "
            "FROM connector_tracks ct "
            "JOIN connector_albums ca ON ca.id = ct.connector_album_id "
            "WHERE ct.id = :id"
        ),
        {"id": track.id},
    )
    row = result.one_or_none()
    return tuple(row) if row is not None else None


class TestConnectorAlbums:
    async def test_tracks_of_one_album_share_the_record_of_the_latest_dump(
        self, db_session: AsyncSession
    ) -> None:
        album = f"alb-{uuid7()}"
        old = {"id": album, "name": "Kid A"}
        latest = {"id": album, "name": "KID A MNESIA"}
        first = await seed_db_connector_track(
            db_session,
            raw_metadata={"album": old},
            last_updated=datetime.now(UTC) - timedelta(days=9),
        )
        second = await seed_db_connector_track(
            db_session, raw_metadata={"album": latest}
        )

        # The second run is the migration run again.
        for _ in range(2):
            await _backfill_connector_side(db_session)

        for track in (first, second):
            assert await _connector_album_of(db_session, track) == (
                album,
                "KID A MNESIA",
                latest,
            )

    async def test_the_older_payload_shape_names_its_album_too(
        self, db_session: AsyncSession
    ) -> None:
        """``{album_id, explicit}``, with the title in the row's own column."""
        shared, alone = f"alb-{uuid7()}", f"alb-{uuid7()}"
        dump = {"id": shared, "name": "Now 45"}
        dumped = await seed_db_connector_track(
            db_session,
            raw_metadata={"album": dump, "album_id": shared, "explicit": False},
            last_updated=datetime.now(UTC) - timedelta(days=9),
        )
        # Newer than the dump, but it says less about the album.
        older_shape = await seed_db_connector_track(
            db_session,
            album="Now 45",
            raw_metadata={"album_id": shared, "explicit": False},
        )
        only_older_shape = await seed_db_connector_track(
            db_session,
            album="Now 46",
            raw_metadata={"album_id": alone, "explicit": False},
        )

        await _backfill_connector_side(db_session)

        for track in (dumped, older_shape):
            assert await _connector_album_of(db_session, track) == (
                shared,
                "Now 45",
                dump,
            )
        assert await _connector_album_of(db_session, only_older_shape) == (
            alone,
            "Now 46",
            {"id": alone, "name": "Now 46"},
        )

    async def test_a_record_already_stored_is_linked_and_left_alone(
        self, db_session: AsyncSession
    ) -> None:
        album = f"alb-{uuid7()}"
        await db_session.execute(
            sa.text(
                "INSERT INTO connector_albums (id, connector_name, "
                "connector_album_identifier, title, raw_metadata, created_at, "
                "updated_at) "
                "VALUES (:id, 'spotify', :album, 'Imported', '{}', now(), now())"
            ),
            {"id": uuid7(), "album": album},
        )
        track = await seed_db_connector_track(
            db_session, raw_metadata={"album": {"id": album, "name": "Dumped"}}
        )

        await _backfill_connector_side(db_session)

        assert await _connector_album_of(db_session, track) == (album, "Imported", {})

    @pytest.mark.parametrize(
        "raw_metadata",
        [
            {},
            {"album": None},
            # The match path stores the album's name, not its dump.
            {"album": "Kid A"},
            {"album": {"id": None, "name": "Local file"}},
            {"album": {"id": "alb-untitled", "name": ""}},
            {"album_id": "alb-no-title", "explicit": False},
            {"album_id": None, "explicit": False},
            # A relinked track: the dump describes another id.
            {"id": "sp-current", "album": {"id": "alb-current", "name": "Kid A"}},
        ],
    )
    async def test_a_payload_that_names_no_album_stays_unlinked(
        self, db_session: AsyncSession, raw_metadata: dict[str, object]
    ) -> None:
        track = await seed_db_connector_track(db_session, raw_metadata=raw_metadata)

        await _backfill_connector_side(db_session)

        assert await _connector_album_of(db_session, track) is None
