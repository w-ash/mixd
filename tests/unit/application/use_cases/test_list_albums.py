"""Unit tests for ListAlbumsUseCase: what reaches the repository, and the cursor."""

from uuid import uuid7

import pytest

from src.application.use_cases.list_albums import ListAlbumsCommand, ListAlbumsUseCase
from src.domain.repositories.album import AlbumListingPage
from tests.fixtures import make_album, make_mock_uow


def _page(*albums, next_page_key=None, **maps) -> AlbumListingPage:
    return AlbumListingPage(
        albums=list(albums),
        total=len(albums),
        track_counts=maps.get("track_counts", {}),
        play_counts=maps.get("play_counts", {}),
        connector_names=maps.get("connector_names", {}),
        cover_urls=maps.get("cover_urls", {}),
        next_page_key=next_page_key,
    )


@pytest.fixture
def uow():
    return make_mock_uow()


async def test_the_side_maps_come_with_the_albums(uow) -> None:
    album = make_album("Swim")
    uow.get_album_repository().list_albums.return_value = _page(
        album,
        track_counts={album.id: 9},
        play_counts={album.id: 40},
        connector_names={album.id: ["spotify"]},
        cover_urls={album.id: "https://img/640"},
    )

    result = await ListAlbumsUseCase().execute(ListAlbumsCommand(user_id="u"), uow)

    assert [a.title for a in result.albums] == ["Swim"]
    assert result.track_counts == {album.id: 9}
    assert result.play_counts == {album.id: 40}
    assert result.connector_names == {album.id: ["spotify"]}
    assert result.cover_urls == {album.id: "https://img/640"}
    assert result.next_cursor is None


async def test_the_filters_reach_the_repository_for_this_user(uow) -> None:
    repo = uow.get_album_repository()
    artist_id = uuid7()

    await ListAlbumsUseCase().execute(
        ListAlbumsCommand(
            user_id="u",
            search="swi",
            artist_id=artist_id,
            sort_by="release_date_desc",
            limit=25,
            offset=50,
        ),
        uow,
    )

    repo.list_albums.assert_called_once_with(
        user_id="u",
        query="swi",
        artist_id=artist_id,
        sort_by="release_date_desc",
        limit=25,
        offset=50,
        after_value=None,
        after_id=None,
        include_total=True,
    )


async def test_the_next_cursor_seeks_past_the_last_row_and_skips_the_count(uow) -> None:
    album = make_album("Swim")
    repo = uow.get_album_repository()
    repo.list_albums.return_value = _page(album, next_page_key=(40, album.id))
    first = await ListAlbumsUseCase().execute(ListAlbumsCommand(user_id="u"), uow)

    await ListAlbumsUseCase().execute(
        ListAlbumsCommand(user_id="u", cursor=first.next_cursor), uow
    )

    kwargs = repo.list_albums.call_args.kwargs
    assert (kwargs["after_value"], kwargs["after_id"]) == (40, album.id)
    assert kwargs["include_total"] is False


def test_an_unknown_sort_takes_the_default() -> None:
    assert (
        ListAlbumsCommand(user_id="u", sort_by="loudest").sort_by == "play_count_desc"
    )
