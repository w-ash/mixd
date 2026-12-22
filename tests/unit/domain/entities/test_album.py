"""The album aggregate: vocabulary, credit rules, and the explicit ends of a mapping."""

from typing import cast
from uuid import uuid7

import pytest

from src.domain.entities import (
    ALBUM_TYPES,
    Album,
    AlbumMapping,
    ArtistCredit,
    ConnectorAlbum,
    ConnectorArtistCredit,
    is_album_type,
)
from tests.fixtures import TEST_USER_ID

_RADIOHEAD = ArtistCredit(credited_name="Radiohead")


class TestAlbumTypeVocabulary:
    def test_types_come_from_the_literal(self) -> None:
        assert {"album", "single", "ep", "other"} == ALBUM_TYPES

    @pytest.mark.parametrize(
        ("value", "expected"), [("ep", True), ("compilation", False), ("Album", False)]
    )
    def test_guard_accepts_members_only(self, value: str, expected: bool) -> None:
        assert is_album_type(value) is expected


class TestAlbumCredits:
    def test_an_album_without_credits_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="at least one artist"):
            Album("OK Computer", user_id=TEST_USER_ID, artists=())

    def test_a_various_artists_album_may_have_no_credits(self) -> None:
        album = Album(
            "For the Birds", user_id=TEST_USER_ID, artists=(), is_various=True
        )
        assert album.artists == ()

    @pytest.mark.parametrize("is_various", [False, True])
    def test_connector_credits_are_rejected(self, is_various: bool) -> None:
        credit = cast(ArtistCredit, ConnectorArtistCredit(credited_name="Radiohead"))
        with pytest.raises(TypeError, match="Expected ArtistCredit"):
            Album(
                "OK Computer",
                user_id=TEST_USER_ID,
                artists=(credit,),
                is_various=is_various,
            )


class TestAlbum:
    def test_title_must_be_a_string(self) -> None:
        with pytest.raises(TypeError):
            Album(cast(str, 123), user_id=TEST_USER_ID, artists=(_RADIOHEAD,))

    def test_two_albums_may_share_a_title_and_artist(self) -> None:
        first, second = (
            Album("Weezer", user_id=TEST_USER_ID, artists=(_RADIOHEAD,)),
            Album("Weezer", user_id=TEST_USER_ID, artists=(_RADIOHEAD,)),
        )
        assert first.id != second.id

    def test_secondary_types_collapse_to_a_set(self) -> None:
        album = Album(
            "Woman Worldwide",
            user_id=TEST_USER_ID,
            artists=(_RADIOHEAD,),
            secondary_types=["live", "remix", "live"],
        )
        assert album.secondary_types == {"live", "remix"}


class TestRequiredFields:
    def test_album_without_user_id_raises(self) -> None:
        with pytest.raises(TypeError, match="user_id"):
            Album("OK Computer", artists=(_RADIOHEAD,))

    @pytest.mark.parametrize("missing", ["user_id", "album_id", "connector_album_id"])
    def test_mapping_states_its_tenant_and_both_ends(self, missing: str) -> None:
        kwargs = {
            "user_id": TEST_USER_ID,
            "album_id": uuid7(),
            "connector_album_id": uuid7(),
            "match_method": "direct",
        }
        del kwargs[missing]
        with pytest.raises(TypeError, match=missing):
            AlbumMapping(**kwargs)


class TestConnectorAlbum:
    def test_canonical_credits_are_rejected(self) -> None:
        with pytest.raises(TypeError, match="Expected ConnectorArtistCredit"):
            ConnectorAlbum("spotify", "alb1", "OK Computer", (_RADIOHEAD,))
