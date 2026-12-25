"""Unit tests for GetArtistDetailUseCase.

Covers assembly (mappings + counts + favorite), the external-URL builders, the
related-project extraction from connector payloads, the artists that the page
includes or sets beside its own, and the not-found path.
"""

from datetime import UTC, datetime
from uuid import UUID, uuid7

import pytest

from src.application.use_cases.get_artist_detail import (
    GetArtistDetailCommand,
    GetArtistDetailUseCase,
)
from src.domain.entities.artist import Artist, ConnectorArtist
from src.domain.exceptions import NotFoundError
from src.domain.matching.artist_groups import ArtistAnswer, ArtistGroup, pair_of
from src.domain.repositories.connector_record import MappedRecord
from tests.fixtures import (
    make_artist,
    make_artist_profile,
    make_mock_artist_favorite_repo,
    make_mock_artist_group_repo,
    make_mock_artist_repo,
    make_mock_connector_record_repo,
)
from tests.fixtures.mocks import make_mock_uow


def _mapping(
    connector_name: str = "spotify",
    identifier: str = "4tZwfgrHOc3mvqYlEYSvVi",
    *,
    name: str = "Daft Punk",
    is_primary: bool = True,
    raw_metadata: dict | None = None,
) -> MappedRecord[ConnectorArtist]:
    return MappedRecord(
        match_method="mbid",
        confidence=95,
        is_primary=is_primary,
        record=ConnectorArtist(
            connector_name=connector_name,
            connector_artist_identifier=identifier,
            name=name,
            raw_metadata=raw_metadata or {},
        ),
    )


@pytest.fixture
def mock_uow():
    return make_mock_uow()


def _shown_alone(uow, name: str) -> Artist:
    """An artist in no group, whose name nobody shares."""
    artist = make_artist(name)
    repo = uow.get_artist_repository()
    repo.get_artist_by_id.return_value = artist
    repo.get_profiles.return_value = {artist.id: make_artist_profile(artist)}
    return artist


class TestGetArtistDetailUseCase:
    """Assembly, URL building and related projects."""

    async def test_assembles_detail(self, mock_uow) -> None:
        artist = make_artist("Daft Punk")
        mock_uow.get_artist_repository().get_artist_by_id.return_value = artist
        mock_uow.get_artist_repository().get_profiles.return_value = {
            artist.id: make_artist_profile(artist, track_count=31, play_count=512)
        }
        mock_uow.get_artist_favorite_repository().get_favorite_status_batch.return_value = {
            artist.id
        }
        mock_uow.get_artist_connector_repository().get_full_mappings.return_value = {
            artist.id: [_mapping()]
        }

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=artist.id), mock_uow
        )

        assert result.profile.artist.name == "Daft Punk"
        assert result.profile.track_count == 31
        assert result.profile.play_count == 512
        assert result.is_favorited is True
        assert len(result.connector_mappings) == 1
        assert result.connector_mappings[0].external_url == (
            "https://open.spotify.com/artist/4tZwfgrHOc3mvqYlEYSvVi"
        )

    async def test_related_projects_from_payloads(self, mock_uow) -> None:
        artist = _shown_alone(mock_uow, "Caribou")
        mock_uow.get_artist_connector_repository().get_full_mappings.return_value = {
            artist.id: [
                _mapping(
                    "musicbrainz",
                    "mbid-1",
                    name="Caribou",
                    raw_metadata={
                        "aliases": [{"name": "Manitoba"}],
                    },
                ),
                _mapping(
                    "discogs",
                    "55",
                    name="Caribou",
                    is_primary=False,
                    raw_metadata={
                        "aliases": ["Daphni"],
                        "members": [{"name": "Dan Snaith", "id": "99"}],
                    },
                ),
            ]
        }

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=artist.id), mock_uow
        )

        by_relation = {(r.name, r.relation) for r in result.related}
        assert ("Manitoba", "alias") in by_relation
        assert ("Daphni", "alias") in by_relation
        assert ("Dan Snaith", "member") in by_relation

    async def test_an_id_tells_two_members_with_one_name_apart(self, mock_uow) -> None:
        """And a member that two records state is listed once."""
        artist = _shown_alone(mock_uow, "Caribou")
        first, second = (
            {"members": [{"name": "John Smith", "id": member_id}]}
            for member_id in ("1", "2")
        )
        mock_uow.get_artist_connector_repository().get_full_mappings.return_value = {
            artist.id: [
                _mapping("discogs", identifier, name="Caribou", raw_metadata=raw)
                for identifier, raw in (("55", first), ("56", second), ("57", first))
            ]
        }

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=artist.id), mock_uow
        )

        assert [r.identifier for r in result.related] == ["1", "2"]

    async def test_malformed_payload_is_ignored(self, mock_uow) -> None:
        artist = _shown_alone(mock_uow, "Broken")
        mock_uow.get_artist_connector_repository().get_full_mappings.return_value = {
            artist.id: [
                _mapping(
                    "musicbrainz",
                    "mbid-2",
                    raw_metadata={"aliases": "not-a-list", "members": [{}, None]},
                )
            ]
        }

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=artist.id), mock_uow
        )

        assert result.related == []

    async def test_missing_artist_raises_not_found(self, mock_uow) -> None:
        mock_uow.get_artist_repository().get_artist_by_id.return_value = None

        with pytest.raises(NotFoundError):
            await GetArtistDetailUseCase().execute(
                GetArtistDetailCommand(user_id="test-user", artist_id=uuid7()), mock_uow
            )


class TestTheArtistsBeside:
    """Justice, with one stray joined to it and three others of that name."""

    async def test_the_page_says_what_it_includes_and_who_else_has_the_name(
        self,
    ) -> None:
        lead, stray, twin, folk, punk, unheard, starred = (
            make_artist("Justice") for _ in range(7)
        )
        counts = {lead: 40, stray: 1, twin: 2, folk: 5, punk: 5, unheard: 0, starred: 0}

        async def _favorites(artist_ids, *, user_id) -> set[UUID]:
            return {starred.id} & set(artist_ids)

        favorites = make_mock_artist_favorite_repo()
        favorites.get_favorite_status_batch.side_effect = _favorites
        said = datetime(2026, 12, 1, tzinfo=UTC)
        others = {twin.id, folk.id, punk.id, unheard.id, starred.id}
        uow = make_mock_uow(
            artist_repo=make_mock_artist_repo(
                get_artist_by_id=lead,
                find_namesakes={lead.id: frozenset(others)},
                get_profiles={
                    artist.id: make_artist_profile(artist, track_count=songs)
                    for artist, songs in counts.items()
                },
            ),
            artist_group_repo=make_mock_artist_group_repo(
                ArtistGroup(lead.id, {lead.id: "mb-fr", stray.id: None}),
                ArtistGroup(folk.id, {folk.id: "mb-folk"}),
                get_answers=[
                    ArtistAnswer(pair_of(lead.id, stray.id), True, said),
                    ArtistAnswer(pair_of(stray.id, punk.id), False, said),
                ],
            ),
            artist_favorite_repo=favorites,
        )

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=stray.id), uow
        )

        def seen(compared):
            return [(c.profile.artist, c.decided_by) for c in compared]

        assert result.profile.artist == lead
        assert seen(result.includes) == [(stray, "user")]
        assert result.is_favorited is False
        # Most songs first. One without a song is in the artist list as a favorite.
        assert seen(result.others) == [
            (folk, "musicbrainz"),
            (punk, "user"),
            (twin, None),
            (starred, None),
        ]

    async def test_what_the_user_parted_is_listed_whatever_its_name(self) -> None:
        """The answer names a member, whose group is shown under Camille. It has no
        library song, and has to be there to be brought back."""
        prince, member, camille = (
            make_artist(name) for name in ("Prince", "The Artist", "Camille")
        )
        uow = make_mock_uow(
            artist_repo=make_mock_artist_repo(
                get_artist_by_id=prince,
                get_profiles={
                    a.id: make_artist_profile(a) for a in (prince, member, camille)
                },
            ),
            artist_group_repo=make_mock_artist_group_repo(
                ArtistGroup(prince.id, {prince.id: "mb-1"}),
                ArtistGroup(camille.id, {camille.id: None, member.id: "mb-1"}),
                get_answers=[
                    ArtistAnswer(
                        pair_of(prince.id, member.id),
                        same=False,
                        answered_at=datetime(2026, 12, 1, tzinfo=UTC),
                    )
                ],
            ),
        )

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=prince.id), uow
        )

        assert [(o.profile.artist, o.decided_by) for o in result.others] == [
            (camille, "user")
        ]
        assert result.shares_name is False

    async def test_an_artist_without_a_library_song_shows_the_one_that_has_some(
        self,
    ) -> None:
        """Its page is open from the credit of a song outside the library."""
        stray, known = make_artist("Justice"), make_artist("Justice")
        uow = make_mock_uow(
            artist_repo=make_mock_artist_repo(
                get_artist_by_id=stray,
                find_namesakes={stray.id: frozenset({known.id})},
                get_profiles={
                    stray.id: make_artist_profile(stray),
                    known.id: make_artist_profile(known, track_count=40),
                },
            )
        )

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=stray.id), uow
        )

        assert [other.profile.artist for other in result.others] == [known]
        assert result.shares_name is True

    async def test_a_group_shows_every_link_and_one_primary_for_each_service(
        self,
    ) -> None:
        lead, stray = make_artist("Justice"), make_artist("Justice")
        uow = make_mock_uow(
            artist_repo=make_mock_artist_repo(
                get_artist_by_id=lead,
                get_profiles={a.id: make_artist_profile(a) for a in (lead, stray)},
            ),
            artist_group_repo=make_mock_artist_group_repo(
                ArtistGroup(lead.id, {lead.id: "mb-1", stray.id: "mb-1"})
            ),
            artist_connector_repo=make_mock_connector_record_repo(
                get_full_mappings={
                    stray.id: [_mapping("spotify", "sp-2"), _mapping("discogs", "d-2")],
                    lead.id: [
                        _mapping("spotify", "sp-0", is_primary=False),
                        _mapping("spotify", "sp-1"),
                    ],
                }
            ),
        )

        result = await GetArtistDetailUseCase().execute(
            GetArtistDetailCommand(user_id="test-user", artist_id=lead.id), uow
        )

        assert [
            (m.connector_artist_identifier, m.is_primary)
            for m in result.connector_mappings
        ] == [("sp-0", False), ("sp-1", True), ("sp-2", False), ("d-2", True)]
