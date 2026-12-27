"""Integration tests for :class:`AlbumRepository`.

The canonical album round trip, the listing's sorts, search, artist filter,
side maps and paging, the ordered track listing across two editions, the artist
of an unlinked credit, which albums are due, track placement, and the tenant
scoping that *is* the isolation.
"""

from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7

from attrs import define, evolve
import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from src.domain.entities import (
    Album,
    Artist,
    ArtistCredit,
    ConnectorAlbum,
    ConnectorAlbumPlacement,
    ConnectorArtistCredit,
    Track,
)
from src.domain.entities.album_facts import AlbumCover, AlbumFacts
from src.domain.matching.album_enrichment import AlbumPayload, TrackPosition
from src.domain.matching.batch_answers import is_due
from src.domain.repositories.album import AlbumIdentity
from src.domain.repositories.connector import ConnectorMappingSpec
from src.domain.repositories.uow import UnitOfWorkProtocol
from src.infrastructure.persistence.database.models import (
    DBAlbum,
    DBAlbumMapping,
    DBConnectorAlbum,
    DBTrack,
)
from tests.fixtures import make_track, put_in_library, seed_db_track
from tests.fixtures.tenants import PREDICATE, TEST_USER_ID, as_owner

_COVER = AlbumCover("https://img/640", 640)


@define
class Library:
    """One user's library, written through the repositories."""

    uow: UnitOfWorkProtocol
    user_id: str

    @property
    def albums(self):
        return self.uow.get_album_repository()

    async def album(self, title: str, *credits: ArtistCredit | str, **fields) -> Album:
        album = Album(
            title=title,
            user_id=self.user_id,
            artists=[
                ArtistCredit(credited_name=credit)
                if isinstance(credit, str)
                else credit
                for credit in credits or ("Radiohead",)
            ],
            **fields,
        )
        await self.albums.save_albums([album])
        return album

    async def owned(self, title: str, *credits: ArtistCredit | str, **fields) -> Album:
        """An album in the library: one of its tracks is."""
        album = await self.album(title, *credits, **fields)
        _ = await self.tracks(album, f"{title}, track 1")
        return album

    async def artist(self, name: str) -> Artist:
        artist = Artist(name=name, user_id=self.user_id)
        _ = await self.uow.get_artist_repository().save_artists([artist])
        return artist

    async def map_artist(self, artist: Artist, service_id: str) -> None:
        """Map a stored Spotify artist record to ``artist``."""
        connectors = self.uow.get_artist_connector_repository()
        stored = await connectors.find_records("spotify", [service_id])
        _ = await connectors.claim_mappings([
            {
                "user_id": self.user_id,
                "artist_id": artist.id,
                "connector_artist_id": stored[service_id].id,
                "connector_name": "spotify",
                "match_method": "direct",
                "confidence": 100,
            }
        ])

    async def tracks(self, album: Album, *titles: str, artists=None) -> list[Track]:
        """New library tracks on ``album``."""
        saved = await self.uow.get_track_repository().save_tracks([
            make_track(
                title=title,
                user_id=self.user_id,
                **({"artists": artists} if artists else {}),
            )
            for title in titles
        ])
        placed = await self.albums.set_track_albums(
            {track.id: album.id for track in saved}, user_id=self.user_id
        )
        assert placed == len(saved)
        await put_in_library(
            self.uow, *(track.id for track in saved), user_id=self.user_id
        )
        return saved

    async def edition(
        self,
        album: Album,
        *,
        connector: str = "spotify",
        covers: Sequence[AlbumCover] = (),
        barcode: str | None = None,
        credits: tuple[ConnectorArtistCredit, ...] = (),
        format: str | None = None,
        release_date: str | None = None,
    ) -> str:
        """Map a new service edition to ``album``, and give its service id."""
        identifier = f"alb-{uuid7()}"
        connectors = self.uow.get_album_connector_repository()
        stored = await connectors.upsert_records(
            connector,
            [
                ConnectorAlbum(
                    connector_name=connector,
                    connector_album_identifier=identifier,
                    title=album.title,
                    artists=credits,
                    covers=covers,
                    barcode=barcode,
                    format=format,
                    release_date=release_date,
                )
            ],
        )
        _ = await connectors.claim_mappings([
            {
                "user_id": self.user_id,
                "album_id": album.id,
                "connector_album_id": stored[identifier].id,
                "connector_name": connector,
                "match_method": "direct",
                "confidence": 100,
            }
        ])
        return identifier

    async def place(
        self,
        track: Track,
        edition: str,
        disc: int | None,
        number: int | None,
        *,
        connector: str = "spotify",
        method: str = "direct_import",
        credits: tuple[ConnectorArtistCredit, ...] = (),
    ) -> None:
        """Map ``track`` to a new service track at a position on ``edition``."""
        _ = await self.uow.get_connector_repository().map_tracks_to_connectors([
            ConnectorMappingSpec(
                track=track,
                connector=connector,
                connector_id=f"trk-{uuid7()}",
                match_method=method,
                confidence=100,
                album=ConnectorAlbumPlacement(
                    album_identifier=edition,
                    title="Edition",
                    artists=credits,
                    facts=AlbumFacts(),
                    disc_number=disc,
                    track_number=number,
                ),
            )
        ])

    async def listed(self, **query) -> list[str]:
        """The titles of the first page, A to Z unless ``query`` sorts them."""
        query = {"sort_by": "title_asc"} | query
        page = await self.albums.list_albums(user_id=self.user_id, **query)
        return [album.title for album in page["albums"]]

    async def track_order(
        self, album: Album
    ) -> list[tuple[str, int | None, int | None]]:
        listed = await self.albums.get_album_tracks(album.id, user_id=self.user_id)
        return [(t.track.title, t.disc_number, t.track_number) for t in listed]

    async def credit_artists(self, album: Album) -> list[UUID | None]:
        shown = await self.albums.get_album_by_id(album.id, user_id=self.user_id)
        return [credit.artist_id for credit in shown.artists]


@pytest.fixture
def library(real_unit_of_work) -> Library:
    return Library(real_unit_of_work, TEST_USER_ID)


@pytest.fixture
def stranger(real_unit_of_work) -> Library:
    return Library(real_unit_of_work, "a-stranger")


class TestSaveAndGet:
    async def test_an_album_round_trips_with_its_credits_in_order(self, library):
        artist = await library.artist("Danger Mouse")
        saved = await library.album(
            "Lux Prima",
            ArtistCredit(credited_name="Karen O", join_phrase=" & "),
            ArtistCredit(credited_name="Danger Mouse", artist_id=artist.id),
            album_type="album",
            secondary_types={"live", "remix"},
            release_date=datetime(2019, 3, 15, tzinfo=UTC),
            release_group_mbid="rg-1",
        )

        loaded = await library.albums.get_album_by_id(saved.id, user_id=library.user_id)

        assert loaded == saved

    async def test_a_various_artists_album_has_no_credits(self, library):
        saved = Album(
            title="Now 42", user_id=library.user_id, artists=(), is_various=True
        )
        await library.albums.save_albums([saved])

        loaded = await library.albums.get_album_by_id(saved.id, user_id=library.user_id)

        assert (loaded.is_various, loaded.artists) == (True, ())


class TestListingSorts:
    async def test_title_sorts_both_directions(self, library):
        for title in ("Kid A", "Amnesiac", "OK Computer"):
            await library.owned(title)

        assert await library.listed(sort_by="title_asc") == [
            "Amnesiac",
            "Kid A",
            "OK Computer",
        ]
        assert await library.listed(sort_by="title_desc") == [
            "OK Computer",
            "Kid A",
            "Amnesiac",
        ]

    async def test_undated_albums_end_the_release_date_sort_across_pages(self, library):
        await library.owned("Undated 1")
        await library.owned("1997", release_date=datetime(1997, 5, 21, tzinfo=UTC))
        await library.owned("Undated 2")
        await library.owned("2000", release_date=datetime(2000, 10, 2, tzinfo=UTC))

        titles = await _walk(library, sort_by="release_date_desc", limit=1)

        assert titles[:2] == ["2000", "1997"]
        assert sorted(titles[2:]) == ["Undated 1", "Undated 2"]

    async def test_the_default_order_is_most_plays_first(self, library, db_session):
        plays = {"Few": (2, 1), "Most": (4, 0), "Never Played": (0,)}
        by_title = {}
        for title, counts in plays.items():
            album = by_title[title] = await library.album(title)
            tracks = await library.tracks(
                album, *(f"{title} {n}" for n in range(len(counts)))
            )
            for track, count in zip(tracks, counts, strict=True):
                await db_session.execute(
                    update(DBTrack)
                    .where(DBTrack.id == track.id)
                    .values(play_count=count)
                )

        page = await library.albums.list_albums(user_id=library.user_id)

        order = ["Most", "Few", "Never Played"]
        assert [album.title for album in page["albums"]] == order
        assert {
            album.title: page["play_counts"][album.id] for album in by_title.values()
        } == {"Few": 3, "Most": 4, "Never Played": 0}
        assert await _walk(library, limit=1) == order
        assert await _walk(library, sort_by="play_count_asc", limit=1) == order[::-1]

    async def test_track_count_orders_pages_and_fills_the_counts(self, library):
        few, many = await library.album("Few"), await library.album("Many")
        await library.tracks(few, "a")
        await library.tracks(many, "b", "c", "d")

        page = await library.albums.list_albums(
            user_id=library.user_id, sort_by="track_count_desc"
        )

        assert [album.title for album in page["albums"]] == ["Many", "Few"]
        assert page["track_counts"] == {many.id: 3, few.id: 1}
        assert await _walk(library, sort_by="track_count_asc", limit=1) == [
            "Few",
            "Many",
        ]
        by_title = await library.albums.list_albums(user_id=library.user_id)
        assert by_title["track_counts"] == page["track_counts"]


class TestWhatTheEditionsState:
    """The type and the date that are shown where MusicBrainz says nothing."""

    async def _shown(self, library: Library, album: Album) -> tuple[object, ...]:
        """Type, secondary types and date, which the page and the list must agree on."""
        opened = await library.albums.get_album_by_id(album.id, user_id=library.user_id)
        page = await library.albums.list_albums(user_id=library.user_id)
        (listed,) = [one for one in page["albums"] if one.id == album.id]
        facts = [
            (
                one.album_type,
                set(one.secondary_types),
                one.release_date and one.release_date.date().isoformat(),
            )
            for one in (opened, listed)
        ]
        assert facts[0] == facts[1]
        return facts[0]

    @pytest.mark.parametrize(
        ("format", "release_date", "shown"),
        [
            ("ep", "1997-05-21", ("ep", set(), "1997-05-21")),
            ("single", "1997-05", ("single", set(), "1997-05-01")),
            ("compilation", "1997", ("album", {"compilation"}, "1997-01-01")),
            ("box", "0000", (None, set(), None)),
            (None, "1997-13-45", (None, set(), "1997-01-01")),
            ("album", None, ("album", set(), None)),
        ],
    )
    async def test_each_form_that_a_service_gives(
        self, library, format, release_date, shown
    ):
        album = await library.owned("Swim")
        _ = await library.edition(
            album, connector="apple", format=format, release_date=release_date
        )

        assert await self._shown(library, album) == shown

    async def test_what_musicbrainz_says_wins_field_by_field(self, library):
        released = datetime(2010, 4, 20, tzinfo=UTC)
        whole = await library.owned("A", album_type="other", release_date=released)
        undated = await library.owned("B", album_type="other", secondary_types={"live"})
        for album in (whole, undated):
            _ = await library.edition(
                album, format="compilation", release_date="2020-01-01"
            )

        assert await self._shown(library, whole) == ("other", set(), "2010-04-20")
        assert await self._shown(library, undated) == ("other", {"live"}, "2020-01-01")

    async def test_a_primary_edition_speaks_first_and_an_empty_one_not(
        self, library, db_session
    ):
        album = await library.owned("Swim")
        _ = await library.edition(album, format="ep", release_date="2001")
        primary = await library.edition(album, format="album", release_date="2002")
        _ = await db_session.execute(
            update(DBAlbumMapping).values(
                is_primary=DBAlbumMapping.connector_album_id
                == select(DBConnectorAlbum.id)
                .where(DBConnectorAlbum.connector_album_identifier == primary)
                .scalar_subquery()
            )
        )
        assert await self._shown(library, album) == ("album", set(), "2002-01-01")

        _ = await db_session.execute(
            update(DBConnectorAlbum)
            .where(DBConnectorAlbum.connector_album_identifier == primary)
            .values(release_date=None)
        )
        assert await self._shown(library, album) == ("album", set(), "2001-01-01")

    async def test_the_date_sort_orders_by_what_is_shown(self, library):
        by_musicbrainz = {"release_date": datetime(2010, 1, 1, tzinfo=UTC)}
        ninth = await library.owned("From 2009")
        _ = await library.edition(ninth, release_date="2009-12-31")
        tenth = await library.owned("From 2010", **by_musicbrainz)
        _ = await library.edition(tenth, release_date="2024")
        eleventh = await library.owned("From 2011")
        _ = await library.edition(eleventh, connector="apple", release_date="2011")
        _ = await library.owned("From nowhere")

        for limit in (1, 50):
            walked = await _walk(library, sort_by="release_date_desc", limit=limit)
            assert walked == ["From 2011", "From 2010", "From 2009", "From nowhere"]


async def _walk(library: Library, **query) -> list[str]:
    """Every title, page by page through the cursor."""
    titles: list[str] = []
    after: tuple[object, UUID] | None = None
    while True:
        page = await library.albums.list_albums(
            user_id=library.user_id,
            after_value=after[0] if after else None,
            after_id=after[1] if after else None,
            include_total=after is None,
            **query,
        )
        titles += [album.title for album in page["albums"]]
        after = page["next_page_key"]
        if after is None:
            return titles
        assert len(titles) < 20, "the cursor does not advance"


class TestListingPaging:
    async def test_an_exactly_full_last_page_emits_no_next_key(self, library):
        for title in ("A", "B", "C", "D"):
            await library.owned(title)

        first = await library.albums.list_albums(
            user_id=library.user_id, sort_by="title_asc", limit=2
        )
        value, last_id = first["next_page_key"]
        second = await library.albums.list_albums(
            user_id=library.user_id,
            sort_by="title_asc",
            limit=2,
            after_value=value,
            after_id=last_id,
        )

        assert (first["total"], value) == (4, "B")
        assert [album.title for album in second["albums"]] == ["C", "D"]
        assert second["next_page_key"] is None

    @pytest.mark.parametrize("sort_by", ["title_asc", "track_count_desc"])
    async def test_a_page_costs_the_same_statements_at_any_size(
        self, library, captured_sql, sort_by
    ):
        for title in ("A", "B", "C", "D"):
            album = await library.album(title)
            await library.tracks(album, f"{title} 1")
            await library.edition(album, covers=[_COVER])

        costs: list[int] = []
        for limit in (1, 4):
            captured_sql.clear()
            await library.albums.list_albums(
                user_id=library.user_id, sort_by=sort_by, limit=limit
            )
            costs.append(len(captured_sql))
            counting = [
                sql
                for sql in captured_sql
                if "AS track_count" in sql and "tracks.album_id IN (" in sql
            ]
            assert len(counting) == 1

        assert costs[0] == costs[1]


class TestListingFilters:
    async def test_search_covers_the_title_and_every_credited_artist(self, library):
        await library.owned("OK Computer", "Radiohead")
        await library.owned("Lux Prima", "Karen O", "Danger Mouse")
        await library.owned("Mouse on the Moon", "Mars Volta")

        assert await library.listed(query="computer") == ["OK Computer"]
        assert await library.listed(query="MOUSE") == ["Lux Prima", "Mouse on the Moon"]
        assert await library.listed(query="nothing") == []

    async def test_the_artist_filter_keeps_linked_and_evidenced_credits(self, library):
        artist, other = await library.artist("Burial"), await library.artist("Four Tet")
        linked = ArtistCredit(credited_name="Burial", artist_id=artist.id)
        await library.owned("Untrue", linked)
        await library.owned(
            "Rounds", ArtistCredit(credited_name="Four Tet", artist_id=other.id)
        )
        evidenced = await library.album("Tunes 2011", "Burial")
        await library.tracks(evidenced, "Kindred", artists=[linked])
        await library.owned("Another Burial", "Burial")

        page = await library.albums.list_albums(
            user_id=library.user_id, artist_id=artist.id, sort_by="title_asc"
        )

        assert [album.title for album in page["albums"]] == ["Tunes 2011", "Untrue"]
        assert page["total"] == 2
        assert {c.artist_id for a in page["albums"] for c in a.artists} == {artist.id}


class TestSideMaps:
    async def test_each_album_names_its_services_and_its_cover(self, library):
        both, bare = await library.owned("Both"), await library.owned("Bare")
        await library.edition(both, connector="tidal")
        await library.edition(both, covers=[_COVER])
        await library.edition(bare)

        page = await library.albums.list_albums(user_id=library.user_id)

        assert page["connector_names"] == {
            both.id: ["spotify", "tidal"],
            bare.id: ["spotify"],
        }
        assert page["cover_urls"] == {both.id: "https://img/640"}

    async def test_a_list_shows_a_thumbnail_and_one_album_its_largest_cover(
        self, library
    ):
        album = await library.owned("Kid A")
        covers = [AlbumCover(f"https://img/{width}", width) for width in (640, 300, 64)]
        await library.edition(album, covers=covers)

        page = await library.albums.list_albums(user_id=library.user_id)
        covers = await library.albums.get_cover_urls(
            [album.id], user_id=library.user_id
        )

        assert page["cover_urls"] == {album.id: "https://img/300"}
        assert covers == {album.id: "https://img/640"}

    async def test_the_primary_editions_cover_wins(self, library):
        album = await library.album("Kid A")
        await library.edition(album, covers=[AlbumCover("primary")])
        await library.edition(album, covers=[_COVER])

        covers = await library.albums.get_cover_urls(
            [album.id], user_id=library.user_id
        )

        assert covers == {album.id: "primary"}


class TestAlbumTracks:
    async def test_the_primary_edition_orders_the_tracks(self, library):
        """The second edition numbers the same tracks in another order."""
        album = await library.album("OK Computer")
        airbag, lucky, bonus = await library.tracks(
            album, "Airbag", "Lucky", "A Reminder"
        )
        primary = await library.edition(album)
        deluxe = await library.edition(album)
        await library.place(lucky, primary, 1, 11)
        await library.place(airbag, primary, 1, 1)
        await library.place(airbag, deluxe, 1, 11)
        await library.place(lucky, deluxe, 1, 1)
        await library.place(bonus, deluxe, 2, 1)

        assert await library.track_order(album) == [
            ("Airbag", 1, 1),
            ("Lucky", 1, 11),
            ("A Reminder", 2, 1),
        ]

    async def test_disc_comes_before_track_and_unplaced_tracks_come_last_by_title(
        self, library
    ):
        album = await library.album("The Wall")
        hey, flesh, zed, alpha = await library.tracks(
            album, "Hey You", "In the Flesh?", "Zed", "Alpha"
        )
        edition = await library.edition(album)
        await library.place(hey, edition, 2, 1)
        await library.place(flesh, edition, 1, 9)
        await library.place(zed, edition, None, None)

        assert await library.track_order(album) == [
            ("In the Flesh?", 1, 9),
            ("Hey You", 2, 1),
            ("Alpha", None, None),
            ("Zed", None, None),
        ]

    async def test_the_primary_that_places_the_most_tracks_orders_them(self, library):
        album = await library.album("Amnesiac")
        first, second = await library.tracks(album, "Packt", "Pyramid Song")
        tidal = await library.edition(album, connector="tidal")
        spotify = await library.edition(album)
        await library.place(second, tidal, 1, 1, connector="tidal")
        await library.place(first, spotify, 1, 1)
        await library.place(second, spotify, 1, 2)

        assert await library.track_order(album) == [
            ("Packt", 1, 1),
            ("Pyramid Song", 1, 2),
        ]

    async def test_a_track_the_edition_does_not_place_keeps_its_own_position(
        self, library
    ):
        """The album is owned mostly through editions other than the primary."""
        album = await library.album("In Rainbows")
        opener, second, third, fourth = await library.tracks(
            album, "Z opener", "Y second", "X third", "W fourth"
        )
        primary = await library.edition(album)
        deluxe = await library.edition(album)
        tidal = await library.edition(album, connector="tidal")
        await library.place(third, primary, 1, 3)
        await library.place(fourth, deluxe, 1, 4)
        await library.place(second, deluxe, 1, 2)
        await library.place(opener, tidal, 1, 1, connector="tidal")

        assert await library.track_order(album) == [
            ("Z opener", 1, 1),
            ("Y second", 1, 2),
            ("X third", 1, 3),
            ("W fourth", 1, 4),
        ]

    async def test_a_tracks_place_on_this_album_beats_its_place_on_a_single(
        self, library
    ):
        album, single = await library.album("Kid A"), await library.album("A Single")
        first, second, bonus = await library.tracks(
            album, "Kid A", "Idioteque", "Bonus"
        )
        primary = await library.edition(album)
        deluxe = await library.edition(album, connector="tidal")
        elsewhere = await library.edition(single)
        await library.place(first, primary, 1, 2)
        await library.place(second, primary, 1, 8)
        await library.place(bonus, elsewhere, 1, 1)
        await library.place(bonus, deluxe, 1, 11, connector="tidal")

        assert await library.track_order(album) == [
            ("Kid A", 1, 2),
            ("Idioteque", 1, 8),
            ("Bonus", 1, 11),
        ]

    async def test_a_track_the_edition_holds_twice_is_shown_once(self, library):
        album = await library.album("Kid A")
        (track,) = await library.tracks(album, "Untitled")
        edition = await library.edition(album)
        await library.place(track, edition, 1, 11)
        await library.place(track, edition, 1, 2)

        # The primary mapping's place, not the lowest one.
        assert await library.track_order(album) == [("Untitled", 1, 11)]

    async def test_the_tracks_carry_their_linked_credits(self, library):
        artist = await library.artist("Radiohead")
        album = await library.album("Kid A")
        credit = ArtistCredit(credited_name="Radiohead", artist_id=artist.id)
        await library.tracks(album, "Idioteque", artists=[credit])

        (entry,) = await library.albums.get_album_tracks(
            album.id, user_id=library.user_id
        )

        assert entry.track.artists == (credit,)
        assert entry.track.album_id == album.id

    async def test_list_tracks_filters_by_album(self, library, real_track_repository):
        album, other = await library.album("Kid A"), await library.album("Amnesiac")
        await library.tracks(album, "Idioteque", "Optimistic")
        await library.tracks(other, "Packt")

        page = await real_track_repository.list_tracks(
            user_id=library.user_id, album_id=album.id, sort_by="title_asc"
        )

        assert [track.title for track in page["tracks"]] == ["Idioteque", "Optimistic"]
        assert page["total"] == 2


class TestCreditArtists:
    async def _edition_credit(
        self, library: Library, album: Album, name: str
    ) -> Artist:
        """Credit ``name`` on an edition of ``album``, by a mapped service artist."""
        artist = await library.artist(name)
        service_id = f"art-{uuid7()}"
        credit = ConnectorArtistCredit(
            credited_name=name, connector_artist_identifier=service_id
        )
        edition = await library.edition(album)
        # The track write is what stores an edition's credits.
        host = make_track(title="Host", user_id=library.user_id)
        (host,) = await library.uow.get_track_repository().save_tracks([host])
        await library.place(host, edition, 1, 1, credits=(credit,))
        await library.map_artist(artist, service_id)
        return artist

    async def test_a_track_credit_of_the_same_name_gives_the_artist(self, library):
        artist = await library.artist("Karen O")
        album = await library.album("Lux Prima", "Karen O", "Danger Mouse")
        await library.tracks(
            album,
            "Ministry",
            "Woman",
            artists=[ArtistCredit(credited_name="Karen O", artist_id=artist.id)],
        )

        assert await library.credit_artists(album) == [artist.id, None]

    async def test_a_mapped_editions_credit_gives_the_artist(self, library):
        album = await library.album("DJ-Kicks", "Kode9")
        artist = await self._edition_credit(library, album, "Kode9")

        assert await library.credit_artists(album) == [artist.id]

    async def test_evidence_that_names_two_artists_names_neither(self, library):
        album = await library.album("Split", "Nirvana")
        await self._edition_credit(library, album, "Nirvana")
        uk_band = await library.artist("Nirvana")
        await library.tracks(
            album,
            "Rainbow Chaser",
            artists=[ArtistCredit(credited_name="Nirvana", artist_id=uk_band.id)],
        )

        assert await library.credit_artists(album) == [None]
        assert (
            await library.albums.link_credit_artists(
                [album.id], user_id=library.user_id
            )
            == 0
        )

    async def test_a_track_that_credits_the_name_twice_is_no_evidence(self, library):
        """Two acts called Nirvana are on one song. The others name the album's."""
        us_band, uk_band = [await library.artist("Nirvana") for _ in range(2)]
        us, uk = [
            ArtistCredit(credited_name="Nirvana", artist_id=artist.id)
            for artist in (us_band, uk_band)
        ]
        album = await library.album("Bleach", "Nirvana")
        await library.tracks(album, "Blew", artists=[us])
        await library.tracks(album, "Both of Us", artists=[us, uk])

        assert await library.credit_artists(album) == [us_band.id]

    @pytest.mark.parametrize("one_is_linked", [False, True])
    async def test_two_credits_of_one_name_take_no_evidence(
        self, library, one_is_linked
    ):
        """The evidence is a name, and it cannot say which of the two it means."""
        artist = await library.artist("Nirvana")
        linked = ArtistCredit(credited_name="Nirvana", artist_id=artist.id)
        album = await library.album(
            "Split", linked if one_is_linked else "Nirvana", "Nirvana"
        )
        await library.tracks(album, "Sliver", artists=[linked])
        stored = [artist.id if one_is_linked else None, None]

        assert await library.credit_artists(album) == stored
        assert (
            await library.albums.link_credit_artists(
                [album.id], user_id=library.user_id
            )
            == 0
        )

    async def test_linking_stores_the_evidence_and_keeps_a_set_link(self, library):
        stored, named = await library.artist("Stored"), await library.artist("Named")
        album = await library.album(
            "Both", ArtistCredit(credited_name="Stored", artist_id=stored.id), "Named"
        )
        await library.tracks(
            album,
            "Song",
            artists=[
                ArtistCredit(credited_name="Stored", artist_id=named.id),
                ArtistCredit(credited_name="Named", artist_id=named.id),
            ],
        )

        linked = await library.albums.link_credit_artists(
            [album.id], user_id=library.user_id
        )
        # Without its evidence, only a stored link is left.
        elsewhere = await library.album("Elsewhere")
        tracks = await library.albums.get_album_tracks(
            album.id, user_id=library.user_id
        )
        track_ids = [t.track.id for t in tracks]
        # No service puts them on the album.
        placement = library.uow.get_album_placement_repository()
        for track_id in track_ids:
            await placement.release_track(
                track_id, left_by=uuid7(), mapped_at=None, user_id=library.user_id
            )
        moved = await library.albums.set_track_albums(
            dict.fromkeys(track_ids, elsewhere.id), user_id=library.user_id
        )
        assert moved == 1

        assert linked == 1
        assert await library.credit_artists(album) == [stored.id, named.id]


class TestDueAlbums:
    async def _due(self, library: Library, limit: int | None = None) -> list[UUID]:
        return await library.albums.list_due_ids(user_id=library.user_id, limit=limit)

    async def _looked_at(
        self,
        db_session: AsyncSession,
        album: Album,
        days_ago: int,
        *,
        version: int | None = 1,
    ) -> None:
        """``version`` is None when the release before lookup versions did it."""
        _ = await db_session.execute(
            update(DBAlbum)
            .where(DBAlbum.id == album.id)
            .values(
                enriched_at=datetime.now(UTC) - timedelta(days=days_ago),
                lookup_version=version,
            )
        )

    async def test_the_query_and_the_rule_name_the_same_albums(
        self, library, db_session
    ):
        for days_ago in (None, 1, 89, 91):
            for mbid in (None, "rg-1"):
                album = await library.owned(f"{days_ago}", release_group_mbid=mbid)
                if days_ago is not None:
                    await self._looked_at(db_session, album, days_ago)
        older_release = await library.owned("whole, but", release_group_mbid="rg-1")
        await self._looked_at(db_session, older_release, 1, version=None)
        ids = list(await db_session.scalars(select(DBAlbum.id)))
        albums = await library.albums.get_owned(ids, user_id=library.user_id)

        due = await self._due(library)

        assert len(albums) == 9
        assert older_release.id in due
        assert sorted(due) == sorted(
            album.id
            for album in albums
            if is_due(
                album.enriched_at, album.release_group_mbid, now=datetime.now(UTC)
            )
        )

    async def test_an_album_nobody_asked_about_comes_first(self, library, db_session):
        old, new = await library.owned("Old"), await library.owned("New")
        await self._looked_at(db_session, old, 100)

        assert await self._due(library) == [new.id, old.id]
        assert await self._due(library, limit=1) == [new.id]

    async def test_an_identified_album_waits_behind_the_others(self, library):
        """Only its cover is open, so it must not hold the others up."""
        _ = await library.owned("Identified", release_group_mbid="rg-1")
        unidentified = await library.owned("Unidentified")

        assert await self._due(library, limit=1) == [unidentified.id]

    async def test_a_look_takes_it_off_the_list(self, library):
        seen, waiting = await library.owned("Seen"), await library.owned("Waiting")

        await library.albums.mark_enriched([seen.id], user_id=library.user_id)

        assert await self._due(library) == [waiting.id]


class TestSetIdentity:
    async def test_each_album_takes_its_own_identity(self, library):
        dated = datetime(1997, 5, 21, tzinfo=UTC)
        ok, single, plain = (
            await library.album("OK Computer"),
            await library.album("Therapy", release_date=dated, album_type="album"),
            await library.album("Untouched"),
        )

        await library.albums.set_identity(
            [
                AlbumIdentity(ok.id, "rg-ok", "album", frozenset(), dated),
                # No date stated: the stored one stays. The type is replaced.
                AlbumIdentity(
                    single.id, "rg-th", "single", frozenset({"live", "remix"}), None
                ),
            ],
            user_id=library.user_id,
        )

        loaded = [
            await library.albums.get_album_by_id(a.id, user_id=library.user_id)
            for a in (ok, single, plain)
        ]
        assert [
            (a.release_group_mbid, a.album_type, a.secondary_types, a.release_date)
            for a in loaded
        ] == [
            ("rg-ok", "album", frozenset(), dated),
            ("rg-th", "single", frozenset({"live", "remix"}), dated),
            (None, None, frozenset(), None),
        ]

    async def test_a_batch_that_states_no_date_keeps_the_stored_ones(self, library):
        dated = datetime(2000, 10, 2, tzinfo=UTC)
        album = await library.album("Kid A", release_date=dated)

        await library.albums.set_identity(
            [AlbumIdentity(album.id, "rg-kid", None, frozenset(), None)],
            user_id=library.user_id,
        )

        loaded = await library.albums.get_album_by_id(album.id, user_id=library.user_id)
        assert (loaded.release_group_mbid, loaded.release_date) == ("rg-kid", dated)


class TestDiscard:
    async def test_only_the_named_albums_go(self, library):
        gone, _ = await library.album("Gone"), await library.owned("Kept")

        await library.albums.discard([gone.id], user_id=library.user_id)

        assert await library.listed() == ["Kept"]

    async def test_an_album_that_holds_a_hidden_track_stays(self, library, db_session):
        """The policy hides the track from the count that precedes a discard."""
        album = await library.album("Shared by mistake")
        async with as_owner(db_session):
            track = await seed_db_track(
                db_session, user_id="a-stranger", album_id=album.id
            )
        counts = await library.albums.count_tracks_by_album(
            [album.id], user_id=library.user_id
        )
        assert counts == {album.id: 0}

        with pytest.raises(IntegrityError, match="fk_tracks_album_id_albums"):
            async with db_session.begin_nested():
                await library.albums.discard([album.id], user_id=library.user_id)

        async with as_owner(db_session):
            await db_session.refresh(track)
        assert track.album_id == album.id


class TestTrackPlacement:
    async def test_a_placed_track_does_not_move(self, library):
        first, second = await library.album("First"), await library.album("Second")
        (track,) = await library.tracks(first, "Song")

        moved = await library.albums.set_track_albums(
            {track.id: second.id}, user_id=library.user_id
        )

        assert (moved, await library.track_order(second)) == (0, [])
        assert await library.track_order(first) == [("Song", None, None)]


class TestTenantIsolation:
    @pytest.mark.owner_role(PREDICATE)
    async def test_no_read_reaches_another_tenants_album(self, library, stranger):
        album = await library.album("Shared Name", release_group_mbid=None)
        await library.tracks(album, "Song")
        await library.edition(album, covers=[_COVER])
        mine = await stranger.owned("Shared Name", "Other")
        repo, user_id = stranger.albums, stranger.user_id

        assert await repo.get_album_by_id(album.id, user_id=user_id) is None
        assert await repo.get_album_tracks(album.id, user_id=user_id) == []
        assert await repo.get_cover_urls([album.id], user_id=user_id) == {}
        assert await repo.count_tracks_by_album([album.id], user_id=user_id) == {
            album.id: 0
        }
        assert await repo.list_due_ids(user_id=user_id) == [mine.id]
        assert await repo.get_owned([album.id, mine.id], user_id=user_id) == [mine]
        page = await repo.list_albums(user_id=user_id, query="Shared")
        assert [a.id for a in page["albums"]] == [mine.id]
        assert page["track_counts"] == {mine.id: 1}
        assert await stranger.listed(query="Radiohead") == []

    @pytest.mark.owner_role(PREDICATE)
    async def test_no_write_reaches_another_tenants_album(self, library, stranger):
        artist = await library.artist("Radiohead")
        album = await library.album("Theirs")
        linked = ArtistCredit(credited_name="Radiohead", artist_id=artist.id)
        await library.tracks(album, "Song", artists=[linked])
        repo, user_id = stranger.albums, stranger.user_id

        await repo.set_identity(
            [AlbumIdentity(album.id, "rg-intruder", "ep", frozenset(), None)],
            user_id=user_id,
        )
        assert await repo.link_credit_artists([album.id], user_id=user_id) == 0
        assert await repo.touch([album.id], user_id=user_id) == 0
        await repo.mark_enriched([album.id], user_id=user_id)
        await repo.discard([album.id], user_id=user_id)

        (kept,) = await library.albums.get_owned([album.id], user_id=library.user_id)
        assert (kept.release_group_mbid, kept.artists[0].artist_id) == (None, None)
        assert kept.enriched_at is None

    @pytest.mark.owner_role(PREDICATE)
    async def test_a_track_and_its_album_must_share_the_tenant(self, library, stranger):
        theirs, mine = await library.album("Theirs"), await stranger.album("Mine")
        their_track, my_track = [
            (
                await one.uow.get_track_repository().save_tracks([
                    make_track(title=title, user_id=one.user_id)
                ])
            )[0]
            for one, title in ((library, "Their song"), (stranger, "My song"))
        ]

        placed = await stranger.albums.set_track_albums(
            {their_track.id: mine.id, my_track.id: theirs.id},
            user_id=stranger.user_id,
        )

        assert placed == 0
        for one, album in ((library, theirs), (stranger, mine)):
            counts = await one.albums.count_tracks_by_album(
                [album.id], user_id=one.user_id
            )
            assert counts == {album.id: 0}

    @pytest.mark.owner_role(PREDICATE)
    async def test_no_placement_reaches_another_tenants_rows(self, library, stranger):
        """The joins and the placements, each asked for by the wrong user."""
        theirs = [await library.album("Swim"), await library.owned("Swim (Live)")]
        await library.albums.set_identity(
            [AlbumIdentity(a.id, "rg-1", "album", frozenset(), None) for a in theirs],
            user_id=library.user_id,
        )
        await library.edition(theirs[0], barcode="1")
        (track,) = await library.tracks(theirs[0], "Kaili")
        placement = stranger.uow.get_album_placement_repository()
        user_id = stranger.user_id

        assert await placement.find_by_titles(["Swim"], user_id=user_id) == []
        assert await placement.find_by_release_groups(["rg-1"], user_id=user_id) == []
        assert await placement.find_by_barcodes(["1"], user_id=user_id) == []
        await placement.release_track(
            track.id, left_by=uuid7(), mapped_at=None, user_id=user_id
        )
        await placement.merge({theirs[1].id: theirs[0].id}, user_id=user_id)
        await stranger.albums.set_credits(
            [evolve(theirs[0], artists=[ArtistCredit("Mine")])], user_id=user_id
        )

        assert await library.listed() == ["Swim", "Swim (Live)"]
        assert await library.track_order(theirs[0]) == [("Kaili", None, None)]
        stored = await library.albums.get_album_by_id(
            theirs[0].id, user_id=library.user_id
        )
        assert [c.credited_name for c in stored.artists] == ["Radiohead"]

    @pytest.mark.owner_role(PREDICATE)
    async def test_a_strangers_links_are_no_evidence(self, library, stranger):
        """Connector editions are shared; what they are mapped to is not."""
        artist = await stranger.artist("Radiohead")
        credit = ConnectorArtistCredit(
            credited_name="Radiohead", connector_artist_identifier=f"art-{uuid7()}"
        )
        album = await library.album("Kid A", "Radiohead")
        (track,) = await library.tracks(album, "Idioteque")
        await library.place(
            track, await library.edition(album), 1, 8, credits=(credit,)
        )
        await stranger.map_artist(artist, credit.connector_artist_identifier)

        assert await library.credit_artists(album) == [None]


class TestEditions:
    async def test_the_edition_with_the_most_tracks_comes_first(self, library):
        album = await library.album("Swim")
        one, two, three = await library.tracks(album, "Odessa", "Sun", "Kaili")
        release, compilation = f"rel-{uuid7()}", f"comp-{uuid7()}"
        await library.place(one, compilation, 1, 9, connector="musicbrainz")
        await library.place(two, release, 1, 1, connector="musicbrainz")
        await library.place(three, release, 1, 2, connector="musicbrainz")
        # Mapped, and no track of the album is on it.
        stated = ConnectorArtistCredit("Caribou")
        mapped = await library.edition(album)
        _ = await library.uow.get_connector_repository().store_album_payloads(
            "spotify",
            [
                AlbumPayload(
                    ConnectorAlbum("spotify", mapped, "Swim", artists=(stated,)), ()
                )
            ],
        )

        editions = await library.albums.find_editions(
            [album.id], user_id=library.user_id
        )

        assert [
            (
                edition.record.connector_album_identifier,
                edition.is_mapped,
                edition.is_primary,
                edition.record.artists,
            )
            for edition in editions[album.id]
        ] == [
            (release, False, False, ()),
            (compilation, False, False, ()),
            (mapped, True, True, (stated,)),
        ]

    @pytest.mark.owner_role(PREDICATE)
    async def test_another_users_album_has_none(self, library, stranger):
        album = await library.album("Swim")
        _ = await library.edition(album)

        assert (
            await library.albums.find_editions([album.id], user_id=stranger.user_id)
            == {}
        )


class TestStoreAlbumPayloads:
    async def _place(
        self,
        library,
        edition: str,
        *positions: TrackPosition,
        credits: tuple[ConnectorArtistCredit, ...] = (),
    ) -> int:
        payload = AlbumPayload(
            ConnectorAlbum("spotify", edition, "Swim", artists=credits), positions
        )
        return await library.uow.get_connector_repository().store_album_payloads(
            "spotify", [payload]
        )

    async def _service_id(self, library, track: Track) -> str:
        mappings = (
            await library.uow.get_connector_repository().get_full_mappings_for_track(
                track.id, user_id=library.user_id
            )
        )
        return mappings[0]["connector_track_id"]

    async def test_a_track_with_no_position_takes_the_stated_one(self, library):
        album = await library.album("Swim")
        edition = await library.edition(album)
        first, second = await library.tracks(album, "Odessa", "Sun")
        await library.place(first, edition, None, None)
        await library.place(second, edition, 1, 7)

        placed = await self._place(
            library,
            edition,
            TrackPosition(await self._service_id(library, first), None, 1),
            # A stored position is the import's, and stays.
            TrackPosition(await self._service_id(library, second), 1, 2),
            TrackPosition("not-in-any-library", 1, 3),
        )

        assert placed == 1
        assert await library.track_order(album) == [
            ("Odessa", None, 1),
            ("Sun", 1, 7),
        ]

    async def test_a_track_on_another_album_record_is_not_moved(self, library):
        album = await library.album("Swim")
        edition, single = await library.edition(album), await library.edition(album)
        (track,) = await library.tracks(album, "Odessa")
        await library.place(track, single, None, None)

        placed = await self._place(
            library,
            edition,
            TrackPosition(await self._service_id(library, track), 1, 1),
        )

        assert placed == 0

    async def test_the_payloads_credits_are_evidence_for_the_albums_artist(
        self, library
    ):
        """An older library's track credits carry no service artist id."""
        artist = await library.artist("Radiohead")
        service_id = f"ar-{uuid7()}"
        album = await library.album("Swim")
        edition = await library.edition(album)

        _ = await self._place(
            library, edition, credits=(ConnectorArtistCredit("Radiohead", service_id),)
        )

        await library.map_artist(artist, service_id)
        assert await library.credit_artists(album) == [artist.id]
