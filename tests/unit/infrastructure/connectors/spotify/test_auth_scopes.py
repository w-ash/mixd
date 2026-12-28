"""The permissions that mixd asks Spotify for: what its capabilities need."""

from src.infrastructure.connectors.spotify.auth import SPOTIFY_SCOPES


def test_the_sign_in_asks_for_what_the_capabilities_need_and_no_more() -> None:
    assert SPOTIFY_SCOPES == [
        "playlist-modify-private",
        "playlist-modify-public",
        "playlist-read-collaborative",
        "playlist-read-private",
        "user-library-read",
        "user-modify-playback-state",
        "user-read-currently-playing",
        "user-read-recently-played",
    ]
