"""The permissions that mixd asks Spotify for: what its capabilities need."""

from src.infrastructure.connectors.spotify.auth import (
    CAPABILITY_SCOPES,
    SPOTIFY_SCOPES,
)


def test_the_sign_in_asks_for_what_the_capabilities_need_and_no_more() -> None:
    assert SPOTIFY_SCOPES == [
        "playlist-modify-private",
        "playlist-modify-public",
        "playlist-read-collaborative",
        "playlist-read-private",
        "user-library-modify",
        "user-library-read",
        "user-modify-playback-state",
        "user-read-currently-playing",
        "user-read-recently-played",
    ]


def test_only_the_likes_that_mixd_sends_need_the_right_to_change_the_library() -> None:
    """A sign-in from before that right was asked for keeps everything else."""
    assert {
        capability
        for capability, scopes in CAPABILITY_SCOPES.items()
        if "user-library-modify" in scopes
    } == {"likes_export"}
