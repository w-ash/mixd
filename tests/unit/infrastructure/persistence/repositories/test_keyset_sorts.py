"""The keyset-sort declarations agree with the ORM models they page over.

A ``KeysetSort`` names a column and asserts two facts about it; a wrong flag
is silent at runtime (a ``nullable=False`` on a nullable column drops the
NULL tail at a page boundary), so this is where the declaration is checked.

A computed sort has no column to check against, so the pairing is the other way
round: the name must be absent from the model and present in the repository's
registry, with a way to attach its column to the listing.
"""

from collections.abc import Mapping
from typing import cast, get_args

import pytest
from sqlalchemy import DateTime

from src.domain.repositories.album import ALBUM_SORTS, AlbumSortBy
from src.domain.repositories.artist import ARTIST_SORTS, ArtistSortBy
from src.domain.repositories.keyset import KeysetSort
from src.domain.repositories.operation_run import OPERATION_RUN_SORT
from src.domain.repositories.play import PLAY_EVENT_SORT
from src.domain.repositories.track import TRACK_SORTS, TrackSortBy
from src.infrastructure.persistence.database.models import (
    DatabaseModel,
    DBAlbum,
    DBArtist,
    DBOperationRun,
    DBTrack,
    DBTrackPlay,
)
from src.infrastructure.persistence.repositories._shared.canonical import TOTALS
from src.infrastructure.persistence.repositories.album.core import (
    COMPUTED_SORT_COLUMNS as ALBUM_SORT_COLUMNS,
)
from src.infrastructure.persistence.repositories.artist.core import (
    COMPUTED_SORT_COLUMNS as ARTIST_SORT_COLUMNS,
)

DECLARED: list[tuple[type[DatabaseModel], KeysetSort]] = [
    *((DBTrack, sort) for sort in TRACK_SORTS.values()),
    *((DBArtist, sort) for sort in ARTIST_SORTS.values() if not sort.computed),
    *((DBAlbum, sort) for sort in ALBUM_SORTS.values() if not sort.computed),
    (DBTrackPlay, PLAY_EVENT_SORT),
    (DBOperationRun, OPERATION_RUN_SORT),
]


class TestSortRegistries:
    @pytest.mark.parametrize(
        ("alias", "registry"),
        [
            (TrackSortBy, TRACK_SORTS),
            (ArtistSortBy, ARTIST_SORTS),
            (AlbumSortBy, ALBUM_SORTS),
        ],
    )
    def test_literal_members_and_mapping_keys_agree(
        self, alias, registry: Mapping[str, KeysetSort]
    ) -> None:
        assert set(registry) == set(get_args(cast("object", alias.__value__)))

    @pytest.mark.parametrize(
        ("model", "registry", "computed"),
        [
            (DBArtist, ARTIST_SORTS, {"track_count", "play_count", "favorited_at"}),
            (DBAlbum, ALBUM_SORTS, {"track_count", "play_count", "shown_date"}),
        ],
    )
    def test_a_computed_sort_is_not_a_stored_column(
        self,
        model: type[DatabaseModel],
        registry: Mapping[str, KeysetSort],
        computed: set[str],
    ) -> None:
        assert {s.column for s in registry.values() if s.computed} == computed
        assert computed.isdisjoint(model.__table__.c.keys())

    def test_the_repositories_attach_every_computed_sort(self) -> None:
        assert set(TOTALS) == {"track_count", "play_count"}
        assert set(ARTIST_SORT_COLUMNS) == {"favorited_at"}
        assert set(ALBUM_SORT_COLUMNS) == {"shown_date"}


class TestDeclaredKeysAreDistinct:
    def test_no_two_declarations_share_a_key(self) -> None:
        keys = [
            sort.key
            for registry in (TRACK_SORTS, ARTIST_SORTS, ALBUM_SORTS)
            for sort in registry.values()
        ] + [PLAY_EVENT_SORT.key, OPERATION_RUN_SORT.key]
        assert len(keys) == len(set(keys))


class TestDeclarationsMatchTheModels:
    def test_columns_exist_and_flags_agree(self) -> None:
        for model, sort in DECLARED:
            column = model.__table__.c[sort.column]
            assert column.nullable == sort.nullable, (model.__name__, sort.column)
            assert isinstance(column.type, DateTime) == sort.is_datetime, (
                model.__name__,
                sort.column,
            )
