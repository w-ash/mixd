"""Integration tests for :class:`AlbumRepository`.

The canonical album round trip, the listing's sorts, search, artist filter,
side maps and paging, the ordered track listing across two editions, the artist
of an unlinked credit, the enrichment queue, track placement, and the tenant
scoping that *is* the isolation in production.
"""

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid7

from attrs import define
import pytest

from src.domain.entities import (
    Album,
    Artist,
    ArtistCredit,
    ConnectorAlbum,
    ConnectorAlbumPlacement,
    ConnectorArtistCredit,
    Track,
)
from src.domain.matching.album_enrichment import AlbumPayload, TrackPosition
from src.domain.repositories.album import AlbumIdentity
from src.domain.repositories.connector import ConnectorMappingSpec
from src.domain.repositories.uow import UnitOfWorkProtocol
from tests.fixtures import make_track

_COVER = {"images": [{"url": "https://img/640", "width": 640, "height": 640}]}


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
        """New tracks on ``album``."""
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
        return saved

    async def edition(
        self,
        album: Album,
        *,
        connector: str = "spotify",
        raw_metadata=None,
        credits: tuple[ConnectorArtistCredit, ...] = (),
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
                    raw_metadata=raw_metadata or {},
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
                    raw_metadata={},
                    disc_number=disc,
                    track_number=number,
                ),
            )
        ])

    async def listed(self, **query) -> list[str]:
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
    return Library(real_unit_of_work, f"album-user-{uuid7()}")


@pytest.fixture
def stranger(real_unit_of_work) -> Library:
    return Library(real_unit_of_work, f"album-stranger-{uuid7()}")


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
            await library.album(title)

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
        await library.album("Undated 1")
        await library.album("1997", release_date=datetime(1997, 5, 21, tzinfo=UTC))
        await library.album("Undated 2")
        await library.album("2000", release_date=datetime(2000, 10, 2, tzinfo=UTC))

        titles = await _walk(library, sort_by="release_date_desc", limit=1)

        assert titles[:2] == ["2000", "1997"]
        assert sorted(titles[2:]) == ["Undated 1", "Undated 2"]

    async def test_track_count_orders_pages_and_fills_the_counts(self, library):
        few, many = await library.album("Few"), await library.album("Many")
        none = await library.album("None")
        await library.tracks(few, "a")
        await library.tracks(many, "b", "c", "d")

        page = await library.albums.list_albums(
            user_id=library.user_id, sort_by="track_count_desc"
        )

        assert [album.title for album in page["albums"]] == ["Many", "Few", "None"]
        assert page["track_counts"] == {many.id: 3, few.id: 1, none.id: 0}
        assert await _walk(library, sort_by="track_count_asc", limit=1) == [
            "None",
            "Few",
            "Many",
        ]
        by_title = await library.albums.list_albums(user_id=library.user_id)
        assert by_title["track_counts"] == page["track_counts"]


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
            await library.album(title)

        first = await library.albums.list_albums(user_id=library.user_id, limit=2)
        value, last_id = first["next_page_key"]
        second = await library.albums.list_albums(
            user_id=library.user_id, limit=2, after_value=value, after_id=last_id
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
            await library.edition(album, raw_metadata=_COVER)

        costs: list[int] = []
        for limit in (1, 4):
            captured_sql.clear()
            await library.albums.list_albums(
                user_id=library.user_id, sort_by=sort_by, limit=limit
            )
            costs.append(len(captured_sql))
            counting = [sql for sql in captured_sql if "GROUP BY tracks" in sql]
            assert len(counting) == 1

        assert costs[0] == costs[1]


class TestListingFilters:
    async def test_search_covers_the_title_and_every_credited_artist(self, library):
        await library.album("OK Computer", "Radiohead")
        await library.album("Lux Prima", "Karen O", "Danger Mouse")
        await library.album("Mouse on the Moon", "Mars Volta")

        assert await library.listed(query="computer") == ["OK Computer"]
        assert await library.listed(query="MOUSE") == ["Lux Prima", "Mouse on the Moon"]
        assert await library.listed(query="nothing") == []

    async def test_the_artist_filter_keeps_linked_and_evidenced_credits(self, library):
        artist, other = await library.artist("Burial"), await library.artist("Four Tet")
        linked = ArtistCredit(credited_name="Burial", artist_id=artist.id)
        await library.album("Untrue", linked)
        await library.album(
            "Rounds", ArtistCredit(credited_name="Four Tet", artist_id=other.id)
        )
        evidenced = await library.album("Tunes 2011", "Burial")
        await library.tracks(evidenced, "Kindred", artists=[linked])
        await library.album("Another Burial", "Burial")

        page = await library.albums.list_albums(
            user_id=library.user_id, artist_id=artist.id
        )

        assert [album.title for album in page["albums"]] == ["Tunes 2011", "Untrue"]
        assert page["total"] == 2
        assert {c.artist_id for a in page["albums"] for c in a.artists} == {artist.id}


class TestSideMaps:
    async def test_each_album_names_its_services_and_its_cover(self, library):
        both, bare = await library.album("Both"), await library.album("Bare")
        await library.edition(both, connector="tidal")
        await library.edition(both, raw_metadata=_COVER)
        await library.edition(bare)

        page = await library.albums.list_albums(user_id=library.user_id)

        assert page["connector_names"] == {
            both.id: ["spotify", "tidal"],
            bare.id: ["spotify"],
        }
        assert page["cover_urls"] == {both.id: "https://img/640"}

    async def test_the_primary_editions_cover_wins(self, library):
        album = await library.album("Kid A")
        await library.edition(album, raw_metadata={"images": [{"url": "primary"}]})
        await library.edition(album, raw_metadata=_COVER)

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
        await library.albums.set_track_albums(
            {t.track.id: elsewhere.id for t in tracks},
            user_id=library.user_id,
            replace=True,
        )

        assert linked == 1
        assert await library.credit_artists(album) == [stored.id, named.id]


class TestEnrichmentQueue:
    async def _queue(self, library: Library, **query) -> list[str]:
        due = await library.albums.list_needing_enrichment(
            user_id=library.user_id, **query
        )
        return [album.title for album in due]

    async def _complete(self, library: Library, title: str) -> tuple[Album, Track, str]:
        """An identified album with a cover, a placed track and a linked credit."""
        artist = await library.artist(title)
        album = await library.album(
            title,
            ArtistCredit(credited_name=title, artist_id=artist.id),
            release_group_mbid=f"rg-{title}",
        )
        (track,) = await library.tracks(album, f"{title} track")
        edition = await library.edition(album, raw_metadata=_COVER)
        await library.place(track, edition, 1, 1)
        return album, track, edition

    async def test_unidentified_albums_are_queued_least_recently_touched_first(
        self, library
    ):
        seen = await library.album("Seen")
        await library.album("Waiting")
        await library.album("Identified", release_group_mbid="rg")
        await library.albums.touch([seen.id], user_id=library.user_id)

        assert await self._queue(library) == ["Waiting", "Seen"]
        assert await self._queue(library, limit=1) == ["Waiting"]

    async def test_older_than_adds_stale_identified_albums(self, library):
        await library.album("Identified", release_group_mbid="rg")
        soon = datetime.now(UTC) + timedelta(minutes=1)

        assert await self._queue(library, older_than=soon - timedelta(days=1)) == []
        assert await self._queue(library, older_than=soon) == ["Identified"]

    async def test_a_complete_album_is_not_queued_for_the_service(self, library):
        _, track, edition = await self._complete(library, "Complete")
        # The row of a dead id has no position to fill.
        await library.place(track, edition, None, None, method="direct_import_stale_id")

        assert await self._queue(library, fill_from="spotify") == []

    async def test_an_album_with_no_cover_on_any_edition_is_queued(self, library):
        artist = await library.artist("Linked")
        bare = await library.album(
            "Bare",
            ArtistCredit(credited_name="Linked", artist_id=artist.id),
            release_group_mbid="rg",
        )
        await library.edition(bare, raw_metadata={"images": []})

        assert await self._queue(library, fill_from="spotify") == ["Bare"]
        assert await self._queue(library) == []

        await library.edition(bare, connector="tidal", raw_metadata=_COVER)

        assert await self._queue(library, fill_from="spotify") == []

    async def test_an_album_with_an_unplaced_track_is_queued(self, library):
        album, _, edition = await self._complete(library, "Positions")
        (unplaced,) = await library.tracks(album, "Unplaced")
        await library.place(unplaced, edition, None, None)

        assert await self._queue(library, fill_from="spotify") == ["Positions"]

    async def test_an_album_with_an_unlinked_credit_is_queued(self, library):
        album = await library.album("Unlinked", release_group_mbid="rg")
        await library.edition(album, raw_metadata=_COVER)

        assert await self._queue(library, fill_from="spotify") == ["Unlinked"]
        # Tidal does not hold this album, so it can fill nothing.
        assert await self._queue(library, fill_from="tidal") == []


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
    async def test_a_discarded_album_frees_its_tracks(self, library):
        gone, kept = await library.album("Gone"), await library.album("Kept")
        (track,) = await library.tracks(gone, "Song")

        await library.albums.discard([gone.id], user_id=library.user_id)

        assert await library.listed() == ["Kept"]
        placed = await library.albums.set_track_albums(
            {track.id: kept.id}, user_id=library.user_id
        )
        assert placed == 1


class TestTrackPlacement:
    async def test_only_a_replace_moves_a_placed_track(self, library):
        first, second = await library.album("First"), await library.album("Second")
        (track,) = await library.tracks(first, "Song")
        move = {track.id: second.id}

        filled = await library.albums.set_track_albums(move, user_id=library.user_id)
        assert (filled, await library.track_order(second)) == (0, [])

        moved = await library.albums.set_track_albums(
            move, user_id=library.user_id, replace=True
        )
        assert (moved, await library.track_order(first)) == (1, [])
        assert await library.track_order(second) == [("Song", None, None)]


class TestTenantIsolation:
    async def test_no_read_reaches_another_tenants_album(self, library, stranger):
        album = await library.album("Shared Name", release_group_mbid=None)
        await library.tracks(album, "Song")
        await library.edition(album, raw_metadata=_COVER)
        mine = await stranger.album("Shared Name", "Other")
        repo, user_id = stranger.albums, stranger.user_id

        assert await repo.get_album_by_id(album.id, user_id=user_id) is None
        assert await repo.get_album_tracks(album.id, user_id=user_id) == []
        assert await repo.get_cover_urls([album.id], user_id=user_id) == {}
        assert await repo.count_tracks_by_album([album.id], user_id=user_id) == {
            album.id: 0
        }
        due = await repo.list_needing_enrichment(user_id=user_id, fill_from="spotify")
        assert [a.id for a in due] == [mine.id]
        page = await repo.list_albums(user_id=user_id, query="Shared")
        assert [a.id for a in page["albums"]] == [mine.id]
        assert await stranger.listed(query="Radiohead") == []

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
        await library.album("Touched later")
        await repo.touch([album.id], user_id=user_id)
        await repo.discard([album.id], user_id=user_id)

        due = await library.albums.list_needing_enrichment(user_id=library.user_id)
        assert [(a.release_group_mbid, a.artists[0].artist_id) for a in due] == [
            (None, None),
            (None, None),
        ]
        # Still the older of the two: the stranger's touch did not move it.
        assert [a.title for a in due] == ["Theirs", "Touched later"]

    async def test_a_track_and_its_album_must_share_the_tenant(self, library, stranger):
        theirs, mine = await library.album("Theirs"), await stranger.album("Mine")
        (their_track,) = await library.tracks(theirs, "Their song")
        (my_track,) = await stranger.tracks(mine, "My song")

        placed = await stranger.albums.set_track_albums(
            {their_track.id: mine.id, my_track.id: theirs.id},
            user_id=stranger.user_id,
            replace=True,
        )

        assert placed == 0
        assert await library.track_order(theirs) == [("Their song", None, None)]
        assert await stranger.track_order(mine) == [("My song", None, None)]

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
        mapped = await library.edition(album)

        editions = await library.albums.find_editions(
            [album.id], user_id=library.user_id
        )

        assert [
            (edition.record.connector_album_identifier, edition.tracks)
            for edition in editions[album.id]
        ] == [(release, 2), (compilation, 1), (mapped, 0)]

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
