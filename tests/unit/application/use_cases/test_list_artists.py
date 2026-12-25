"""Unit tests for ListArtistsUseCase.

Command -> result flow with a mocked repository: the use case forwards filters,
encodes the next-page cursor, falls back to the default sort on garbage, and
finds the artists that share a name.
"""

from datetime import UTC, datetime
from uuid import uuid7

import pytest

from src.application.pagination import PageCursor, encode_cursor
from src.application.use_cases.list_artists import (
    ListArtistsCommand,
    ListArtistsUseCase,
)
from src.domain.matching.artist_groups import ArtistAnswer, ArtistGroup, pair_of
from src.domain.repositories.artist import ARTIST_SORTS, ArtistListingPage
from tests.fixtures import (
    make_artist,
    make_artist_profile,
    make_mock_artist_favorite_repo,
    make_mock_artist_group_repo,
    make_mock_artist_repo,
)
from tests.fixtures.mocks import make_mock_uow


def _page(
    artists=(),
    total=0,
    track_counts=None,
    play_counts=None,
    favorited_ids=frozenset(),
    connector_names=None,
    next_page_key=None,
) -> ArtistListingPage:
    return ArtistListingPage(
        artists=list(artists),
        total=total,
        track_counts=dict(track_counts or {}),
        play_counts=dict(play_counts or {}),
        favorited_ids=set(favorited_ids),
        connector_names=dict(connector_names or {}),
        next_page_key=next_page_key,
    )


@pytest.fixture
def mock_uow():
    return make_mock_uow()


class TestListArtistsUseCase:
    """Happy path, filter forwarding, cursors and sort fallback."""

    async def test_returns_artists_with_side_maps(self, mock_uow) -> None:
        artist = make_artist("Caribou")
        mock_uow.get_artist_repository().list_artists.return_value = _page(
            artists=[artist],
            total=1,
            track_counts={artist.id: 12},
            play_counts={artist.id: 340},
            favorited_ids={artist.id},
            connector_names={artist.id: ["spotify", "lastfm"]},
        )

        result = await ListArtistsUseCase().execute(
            ListArtistsCommand(user_id="test-user"), mock_uow
        )

        assert [a.name for a in result.artists] == ["Caribou"]
        assert result.total == 1
        assert result.track_counts[artist.id] == 12
        assert result.play_counts[artist.id] == 340
        assert artist.id in result.favorited_ids
        assert result.connector_names[artist.id] == ["spotify", "lastfm"]
        assert result.next_cursor is None

    async def test_forwards_filters(self, mock_uow) -> None:
        repo = mock_uow.get_artist_repository()
        repo.list_artists.return_value = _page()

        await ListArtistsUseCase().execute(
            ListArtistsCommand(
                user_id="test-user",
                search="cari",
                favorites_only=True,
                sort_by="track_count_desc",
                limit=25,
                offset=50,
            ),
            mock_uow,
        )

        repo.list_artists.assert_called_once_with(
            user_id="test-user",
            query="cari",
            favorites_only=True,
            among=None,
            sort_by="track_count_desc",
            limit=25,
            offset=50,
            after_value=None,
            after_id=None,
            include_total=True,
        )

    async def test_next_cursor_seeks_past_the_last_row(self, mock_uow) -> None:
        """Handing the returned cursor back resumes after the page's last artist."""
        artist = make_artist("Daphni")
        repo = mock_uow.get_artist_repository()
        repo.list_artists.return_value = _page(
            artists=[artist], next_page_key=(12, artist.id)
        )

        first = await ListArtistsUseCase().execute(
            ListArtistsCommand(user_id="test-user"), mock_uow
        )
        assert first.next_cursor is not None
        repo.list_artists.return_value = _page()
        await ListArtistsUseCase().execute(
            ListArtistsCommand(user_id="test-user", cursor=first.next_cursor), mock_uow
        )

        kwargs = repo.list_artists.call_args.kwargs
        assert kwargs["after_value"] == 12
        assert kwargs["after_id"] == artist.id
        assert kwargs["include_total"] is False

    async def test_cursor_seeks_and_skips_the_count(self, mock_uow) -> None:
        repo = mock_uow.get_artist_repository()
        repo.list_artists.return_value = _page()
        last_id = uuid7()
        cursor = encode_cursor(
            PageCursor(
                sort_key=ARTIST_SORTS["name_asc"].key,
                sort_value="Caribou",
                last_id=last_id,
            )
        )

        await ListArtistsUseCase().execute(
            ListArtistsCommand(user_id="test-user", cursor=cursor, sort_by="name_asc"),
            mock_uow,
        )

        kwargs = repo.list_artists.call_args.kwargs
        assert kwargs["after_value"] == "Caribou"
        assert kwargs["after_id"] == last_id
        assert kwargs["include_total"] is False

    async def test_cursor_from_another_sort_falls_back_to_page_one(
        self, mock_uow
    ) -> None:
        repo = mock_uow.get_artist_repository()
        repo.list_artists.return_value = _page()
        cursor = encode_cursor(
            PageCursor(sort_key="name_asc", sort_value="X", last_id=uuid7())
        )

        await ListArtistsUseCase().execute(
            ListArtistsCommand(
                user_id="test-user", cursor=cursor, sort_by="track_count_desc"
            ),
            mock_uow,
        )

        kwargs = repo.list_artists.call_args.kwargs
        assert kwargs["after_id"] is None
        assert kwargs["include_total"] is True

    async def test_invalid_cursor_falls_back_to_offset(self, mock_uow) -> None:
        repo = mock_uow.get_artist_repository()
        repo.list_artists.return_value = _page()

        await ListArtistsUseCase().execute(
            ListArtistsCommand(user_id="test-user", cursor="not-a-cursor"), mock_uow
        )

        assert repo.list_artists.call_args.kwargs["after_id"] is None

    def test_unknown_sort_takes_the_default(self) -> None:
        command = ListArtistsCommand(user_id="test-user", sort_by="nonsense")

        assert command.sort_by == "play_count_desc"


class TestSharedNames:
    async def test_an_artist_whose_name_another_one_has_comes_with_its_profile(
        self,
    ) -> None:
        """ "Burial" is shared too, but the other one is not in the artist list."""
        mono, other_mono, burial, unheard = (
            make_artist(name) for name in ("Mono", "MONO", "Burial", "Burial")
        )
        profiles = {
            artist.id: make_artist_profile(artist, track_count=songs)
            for artist, songs in ((mono, 9), (other_mono, 1), (burial, 5), (unheard, 0))
        }
        uow = make_mock_uow(
            artist_repo=make_mock_artist_repo(
                list_artists=_page(artists=[mono, burial]),
                find_namesakes={
                    mono.id: frozenset({other_mono.id}),
                    burial.id: frozenset({unheard.id}),
                },
                get_profiles=profiles,
            )
        )

        result = await ListArtistsUseCase().execute(
            ListArtistsCommand(user_id="test-user"), uow
        )

        assert result.namesakes == {mono.id: profiles[mono.id]}

    async def test_the_same_name_filter_keeps_what_nobody_decided(self) -> None:
        """MusicBrainz tells the first two apart, and says nothing about a favorite.

        One of the two named Burial has no library song, so it asks nothing.
        """
        known, other_act, favorite = (make_artist("Mono") for _ in range(3))
        burial, unheard = make_artist("Burial"), make_artist("Burial")
        ids = {known.id, other_act.id, favorite.id}
        repo = make_mock_artist_repo(
            list_artists=_page(),
            find_namesakes={i: frozenset(ids - {i}) for i in ids}
            | {burial.id: frozenset({unheard.id}), unheard.id: frozenset({burial.id})},
            get_profiles={
                a.id: make_artist_profile(
                    a, track_count=0 if a in (favorite, unheard) else 3
                )
                for a in (known, other_act, favorite, burial, unheard)
            },
        )
        favorites = make_mock_artist_favorite_repo()
        favorites.get_favorite_status_batch.return_value = {favorite.id}
        uow = make_mock_uow(
            artist_repo=repo,
            artist_favorite_repo=favorites,
            artist_group_repo=make_mock_artist_group_repo(
                ArtistGroup(known.id, {known.id: "mb-1"}),
                ArtistGroup(other_act.id, {other_act.id: "mb-2"}),
                get_answers=[
                    ArtistAnswer(
                        pair_of(known.id, favorite.id),
                        same=False,
                        answered_at=datetime(2026, 12, 1, tzinfo=UTC),
                    )
                ],
            ),
        )

        _ = await ListArtistsUseCase().execute(
            ListArtistsCommand(user_id="test-user", same_name=True), uow
        )

        assert repo.list_artists.await_args.kwargs["among"] == {
            other_act.id,
            favorite.id,
        }
