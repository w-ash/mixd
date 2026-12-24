"""Tests for ``mixd albums …``: the options reach the use case as given."""

from datetime import UTC, datetime
from unittest.mock import patch
from uuid import uuid7

import pytest
from typer.testing import CliRunner

from src.application.use_cases._shared.track_annotations import TrackAnnotations
from src.application.use_cases.enrich_albums import EnrichAlbumsResult
from src.application.use_cases.get_album_detail import (
    AlbumConnectorMappingInfo,
    GetAlbumDetailResult,
)
from src.application.use_cases.list_albums import ListAlbumsResult
from src.domain.entities.operations import OperationResult
from src.domain.exceptions import NotFoundError
from src.domain.repositories.album import AlbumTrack
from src.interface.cli.app import app
from tests.fixtures import make_album, make_track, plain

_LIST = "src.application.use_cases.list_albums.run_list_albums"
_DETAIL = "src.application.use_cases.get_album_detail.run_get_album_detail"


def test_enrich_help_says_that_one_run_takes_every_album_due() -> None:
    result = CliRunner().invoke(
        app, ["albums", "enrich", "--help"], env={"COLUMNS": "200"}
    )

    assert "default: all that are due" in result.output


def test_enrich_forwards_its_selectors_and_says_a_dry_run_wrote_nothing() -> None:
    outcome = EnrichAlbumsResult(result=OperationResult(operation_name="Album"))
    with patch(
        "src.application.use_cases.enrich_albums.run_enrich_albums",
        return_value=outcome,
    ) as run:
        result = CliRunner().invoke(
            app,
            [
                "albums",
                "enrich",
                "--limit",
                "5",
                "--refresh-older-than-days",
                "7",
                "--dry-run",
            ],
        )

    assert result.exit_code == 0
    assert "nothing was written" in result.output
    assert run.call_args.kwargs["limit"] == 5
    assert run.call_args.kwargs["refresh_older_than_days"] == 7
    assert run.call_args.kwargs["dry_run"] is True


def test_list_forwards_its_filters_and_prints_a_row_per_album() -> None:
    # Rich reads ``[deluxe]`` as markup unless the title is escaped.
    album = make_album("Swim [deluxe]", artists=[], is_various=True)
    artist_id = uuid7()
    listing = ListAlbumsResult(
        albums=[album],
        total=1,
        limit=20,
        offset=0,
        track_counts={album.id: 9},
        play_counts={album.id: 4031},
        connector_names={album.id: ["spotify"]},
    )
    with patch(_LIST, return_value=listing) as run:
        result = CliRunner().invoke(
            app,
            [
                "albums",
                "list",
                "-q",
                "swi",
                "--artist",
                str(artist_id),
                "--sort",
                "track_count_desc",
                "--limit",
                "20",
            ],
            env={"COLUMNS": "200"},
        )

    assert result.exit_code == 0
    printed = plain(result.output)
    for cell in ("Swim [deluxe]", "Various Artists", "9", "4031", "spotify"):
        assert cell in printed
    kwargs = run.call_args.kwargs
    assert (kwargs["search"], kwargs["artist_id"]) == ("swi", artist_id)
    assert (kwargs["sort_by"], kwargs["limit"]) == ("track_count_desc", 20)


@pytest.mark.parametrize(
    "arguments",
    [
        ["list", "--sort", "loudest"],
        ["list", "--artist", "caribou"],
        ["show", "swim"],
    ],
    ids=["sort", "artist", "album"],
)
def test_a_bad_argument_is_a_usage_error(arguments: list[str]) -> None:
    result = CliRunner().invoke(app, ["albums", *arguments])

    assert result.exit_code == 2
    assert "Traceback" not in result.output


def test_show_prints_the_tracks_in_order_and_the_editions() -> None:
    album = make_album(
        "Swim",
        "Caribou",
        album_type="album",
        secondary_types=frozenset({"live"}),
        release_date=datetime(2010, 4, 19, tzinfo=UTC),
    )
    detail = GetAlbumDetailResult(
        album=album,
        tracks=[
            AlbumTrack(make_track(title="Odessa"), 1, 1),
            AlbumTrack(make_track(title="Sun"), None, None),
        ],
        outside_library_ids=set(),
        liked_track_ids=set(),
        annotations=TrackAnnotations(preferences={}, tags={}),
        cover_url=None,
        connector_mappings=[
            AlbumConnectorMappingInfo(
                connector_name="spotify",
                connector_album_identifier="al-1",
                title="Swim (Remastered)",
                is_primary=True,
                match_method="direct_import",
                confidence=100,
                external_url="https://open.spotify.com/album/al-1",
            )
        ],
    )
    with patch(_DETAIL, return_value=detail) as run:
        result = CliRunner().invoke(
            app, ["albums", "show", str(album.id)], env={"COLUMNS": "200"}
        )

    assert result.exit_code == 0
    assert run.call_args.kwargs["album_id"] == album.id
    printed = plain(result.output)
    assert "released 2010-04-19 · type album (live)" in printed
    assert printed.index("Odessa") < printed.index("Sun")
    assert "Swim (Remastered)" in printed
    assert "https://open.spotify.com/album/al-1" in printed


def test_show_of_an_unknown_album_exits_one() -> None:
    with patch(_DETAIL, side_effect=NotFoundError("Album not found")):
        result = CliRunner().invoke(app, ["albums", "show", str(uuid7())])

    assert result.exit_code == 1
    assert "Album not found" in result.output
    assert "Traceback" not in result.output
